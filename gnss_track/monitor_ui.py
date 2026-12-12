"""城市低空物流航迹监管的 Tk 桌面原型。"""

from pathlib import Path
from queue import Empty, Full, Queue
from threading import Event, Thread
from time import monotonic
import tkinter as tk
from tkinter import filedialog, ttk

from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg
from matplotlib.figure import Figure
import numpy as np

from .monitor import MonitorSession, OfflineResult
from .monitor_sources import replay_updates, serial_updates
from .track import ENU_COLUMNS, WGS84_COLUMNS, read_track

BG = "#eef3f8"
INK = "#183049"
MUTED = "#48617a"
BLUE = "#2164b0"
TEAL = "#007d73"
AMBER = "#986022"
WHITE = "#ffffff"
FONT = "Microsoft YaHei UI"


class MonitorWindow:
    def __init__(self, root: tk.Tk, args, parameters: dict[str, float]):
        self.root = root
        self.args = args
        self.parameters = parameters
        self.session: MonitorSession | None = None
        self.result: OfflineResult | None = None
        self.events = Queue(maxsize=512)
        self.stop_event: Event | None = None
        self.acquiring = False
        self.reconstructing = False
        self.serial_active = False
        self.elapsed_s = 0.0
        self.started_s = 0.0
        self.parser_failures = 0
        self.late_frames = 0
        self.event_count = -1
        self.dirty = True

        root.title("低空物流航迹监管")
        root.configure(bg=BG)
        root.geometry(f"{min(1210, root.winfo_screenwidth() - 35)}x"
                      f"{min(810, root.winfo_screenheight() - 85)}")
        root.minsize(875, 620)
        root.protocol("WM_DELETE_WINDOW", self._close)
        style = ttk.Style(root)
        style.theme_use("clam")
        style.configure("TLabel", font=(FONT, 10))
        style.configure("TButton", font=(FONT, 10), padding=(9, 5))
        style.configure("Primary.TButton", foreground=WHITE, background=BLUE)
        style.map("Primary.TButton", background=[("active", "#174f90"), ("disabled", "#7690aa")])

        self.log = tk.StringVar(value=str(args.nmea or ""))
        self.port = tk.StringVar(value=args.port or "COM3")
        self.baudrate = tk.StringVar(value=str(args.baudrate))
        self.speed = tk.StringVar(value=f"{args.replay_speed:g}")
        self.reference_path = tk.StringVar(value=str(args.reference or ""))
        self.reference_coordinates = tk.StringVar(value=args.reference_coordinates.upper())
        self.status = tk.StringVar(value="等待接入")
        self._build()
        self._sync_buttons()
        root.after(70, self._poll)
        if args.nmea:
            root.after_idle(self.start_replay)
        elif args.port:
            root.after_idle(self.start_serial)

    def _label(self, parent, text, *, size=10, fg=INK, bg=WHITE, bold=False, **kwargs):
        return tk.Label(parent, text=text, font=(FONT, size, "bold" if bold else "normal"),
                        fg=fg, bg=bg, **kwargs)

    def _browse(self, target, types):
        path = filedialog.askopenfilename(parent=self.root, filetypes=types)
        if path:
            target.set(path)

    def _build(self):
        header = tk.Frame(self.root, bg=INK, padx=21, pady=11)
        header.pack(fill="x")
        self._label(header, "低空物流航迹监管", size=19, fg=WHITE, bg=INK, bold=True).pack(side="left")
        tk.Label(header, textvariable=self.status, bg=INK, fg="#d2e6fc",
                 font=(FONT, 10), anchor="e").pack(side="right", fill="x", expand=True)

        controls = tk.Frame(self.root, bg=WHITE, padx=13, pady=8)
        controls.pack(fill="x", padx=16, pady=(13, 8))
        controls.grid_columnconfigure(1, weight=1)
        controls.grid_columnconfigure(6, weight=1)
        self._label(controls, "NMEA 日志").grid(row=0, column=0, sticky="w", padx=(0, 8))
        ttk.Entry(controls, textvariable=self.log, width=31).grid(row=0, column=1, sticky="ew")
        ttk.Button(controls, text="浏览", command=lambda: self._browse(
            self.log, [("NMEA 日志", "*.nmea *.log *.txt"), ("所有文件", "*")])
        ).grid(row=0, column=2, padx=5)
        ttk.Combobox(controls, textvariable=self.speed, values=("1", "2", "5", "10", "20"),
                     width=4).grid(row=0, column=3, padx=(1, 2))
        self._label(controls, "倍速").grid(row=0, column=4)
        self._label(controls, "串口 / 波特率").grid(row=0, column=5, padx=(16, 5))
        serial_fields = tk.Frame(controls, bg=WHITE)
        serial_fields.grid(row=0, column=6, sticky="w")
        ttk.Entry(serial_fields, textvariable=self.port, width=7).pack(side="left")
        ttk.Combobox(serial_fields, textvariable=self.baudrate, width=7,
                     values=("4800", "9600", "38400", "115200")).pack(side="left", padx=(5, 0))
        self.serial_button = ttk.Button(controls, text="连接串口", command=self.start_serial)
        self.serial_button.grid(row=0, column=7, padx=(8, 0))
        self.replay_button = ttk.Button(controls, text="开始回放", style="Primary.TButton",
                                        command=self.start_replay)
        self.replay_button.grid(row=0, column=8, padx=(8, 0))

        self._label(controls, "参考 CSV").grid(row=1, column=0, sticky="w")
        ttk.Entry(controls, textvariable=self.reference_path).grid(row=1, column=1, sticky="ew")
        ttk.Button(controls, text="浏览", command=lambda: self._browse(
            self.reference_path, [("参考 CSV", "*.csv"), ("所有文件", "*")])
        ).grid(row=1, column=2, padx=5, pady=(4, 0))
        ttk.Combobox(controls, textvariable=self.reference_coordinates,
                     values=("WGS84", "ENU"), width=7, state="readonly"
                     ).grid(row=1, column=3, columnspan=2, sticky="w")
        self._label(controls, "可选 · 用于离线精度评估", fg=MUTED).grid(
            row=1, column=5, columnspan=2, sticky="w", padx=(16, 0))
        self.stop_button = ttk.Button(controls, text="停止接收", command=self.stop)
        self.stop_button.grid(row=1, column=7, padx=(8, 0), pady=(4, 0))
        self.rts_button = ttk.Button(controls, text="离线 RTS", style="Primary.TButton",
                                     command=self.start_rts)
        self.rts_button.grid(row=1, column=8, padx=(8, 0), pady=(4, 0))

        cards = tk.Frame(self.root, bg=BG)
        cards.pack(fill="x", padx=16, pady=(0, 8))
        self.card_values = []
        for i, name in enumerate(("定位状态", "原始定位覆盖率", "使用卫星 / HDOP", "异常点")):
            cards.grid_columnconfigure(i, weight=1, uniform="cards")
            item = tk.Frame(cards, bg=WHITE, padx=12, pady=7)
            item.grid(row=0, column=i, sticky="ew", padx=(0, 6 if i < 3 else 0))
            self._label(item, name, fg=MUTED).pack(anchor="w")
            value = self._label(item, "—", size=16, bold=True)
            value.pack(anchor="w")
            self.card_values.append(value)

        body = tk.Frame(self.root, bg=BG)
        body.pack(fill="both", expand=True, padx=16, pady=(0, 13))
        body.grid_columnconfigure(0, weight=1)
        body.grid_rowconfigure(0, weight=1)
        plot_card = tk.Frame(body, bg=WHITE, padx=8, pady=8)
        plot_card.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
        legend = tk.Frame(plot_card, bg=WHITE)
        legend.pack(fill="x", padx=8)
        self._label(legend, "平面航迹 · ENU 米制", size=12, bold=True).pack(side="left")
        for label, color in (("原始", "#8797a8"), ("实时 Kalman", BLUE),
                             ("离线 RTS", TEAL), ("参考", INK)):
            self._label(legend, f"● {label}", fg=color).pack(side="right", padx=5)
        fig = Figure(figsize=(7, 5), facecolor=WHITE, layout="constrained")
        self.axis = fig.add_subplot(111)
        self.axis.set(xlabel="E (m)", ylabel="N (m)", aspect="equal")
        self.axis.set_facecolor("#f8fafd")
        self.axis.grid(color="#dce5f0", alpha=0.85)
        self.axis.set_axisbelow(True)
        self.axis.tick_params(labelcolor=MUTED, labelsize=9)
        for spine in self.axis.spines.values():
            spine.set_color("#d4deeb")
        self.raw_line, = self.axis.plot([], [], ".", color="#8797a8", markersize=3, alpha=0.65)
        self.live_line, = self.axis.plot([], [], color=BLUE, linewidth=1.9)
        self.rts_line, = self.axis.plot([], [], color=TEAL, linewidth=1.7)
        self.truth_line, = self.axis.plot([], [], "--", color=INK, linewidth=1.25, alpha=0.75)
        self.canvas = FigureCanvasTkAgg(fig, master=plot_card)
        self.canvas.get_tk_widget().pack(fill="both", expand=True)

        side = tk.Frame(body, width=265, padx=12, pady=9, bg=WHITE)
        side.grid(row=0, column=1, sticky="ns")
        side.grid_propagate(False)
        side.grid_rowconfigure(5, weight=1)
        side.grid_columnconfigure(0, weight=1)
        self._label(side, "实时指标", size=12, bold=True).grid(row=0, sticky="w")
        self.live_metrics = self._label(side, "", justify="left", anchor="nw", fg=MUTED)
        self.live_metrics.grid(row=1, sticky="ew", pady=(5, 10))
        self._label(side, "离线精度", size=12, bold=True).grid(row=2, column=0, sticky="w")
        self.offline_metrics = self._label(side, "等待离线 RTS", justify="left", anchor="nw",
                                           fg=MUTED, wraplength=235)
        self.offline_metrics.grid(row=3, column=0, sticky="ew", pady=(5, 10))
        self._label(side, "近期告警", size=12, bold=True).grid(row=4, column=0, sticky="w")
        self.alert_list = tk.Listbox(side, font=(FONT, 9), bg="#f4f7fb", fg=INK,
                                     bd=0, highlightthickness=0, activestyle="none", height=7)
        self.alert_list.grid(row=5, column=0, sticky="nsew", pady=(5, 0))

    def _sync_buttons(self):
        idle = not (self.acquiring or self.reconstructing)
        self.replay_button.configure(state="normal" if idle else "disabled")
        self.serial_button.configure(state="normal" if idle else "disabled")
        self.stop_button.configure(state="normal" if self.acquiring else "disabled")
        ready = idle and self.session is not None and self.session.origin is not None
        self.rts_button.configure(state="normal" if ready else "disabled")

    def _start(self, source, label: str, *, serial: bool = False) -> None:
        if self.acquiring or self.reconstructing:
            return
        self.stop_event = Event()
        self.session = MonitorSession(self.parameters, max_hdop=self.args.max_hdop,
                                      grid_step_s=self.args.grid_step_s,
                                      loss_timeout_s=self.args.loss_timeout_s)
        self.result = None
        self.acquiring = True
        self.serial_active = serial
        self.parser_failures = self.late_frames = 0
        self.elapsed_s = 0.0
        self.started_s = monotonic()
        self.event_count = -1
        self.dirty = True
        self.offline_metrics.configure(text="停止接收后可运行 RTS")
        self.status.set(label)
        self._sync_buttons()

        stop = self.stop_event

        def worker():
            try:
                for update in source(stop):
                    while True:
                        try:
                            self.events.put(("epoch", update), timeout=0.15)
                            break
                        except Full:
                            if stop.is_set():
                                break
            except (OSError, ValueError) as error:
                self.events.put(("error", str(error)))
            finally:
                self.events.put(("finished", None))

        Thread(target=worker, daemon=True).start()

    def start_replay(self):
        try:
            speed = float(self.speed.get())
            path = Path(self.log.get().strip())
            if not 0 < speed < float("inf") or not path.is_file():
                raise ValueError
        except (OSError, ValueError):
            self.status.set("请选择有效日志并填写正数倍速")
            return
        self._start(lambda stop: replay_updates(path, speed, stop), f"正在回放 · {path.name}")

    def start_serial(self):
        try:
            baudrate = int(self.baudrate.get())
            if baudrate <= 0 or not self.port.get().strip():
                raise ValueError
        except ValueError:
            self.status.set("请填写串口号和正整数波特率")
            return
        port = self.port.get().strip()
        self._start(lambda stop: serial_updates(port, baudrate, stop),
                    f"串口接收 · {port} / {baudrate}", serial=True)

    def stop(self):
        if self.stop_event is not None:
            self.stop_event.set()
            self.status.set("正在停止接收")
            self.stop_button.configure(state="disabled")

    def _close(self):
        if self.stop_event is not None:
            self.stop_event.set()
        self.root.destroy()

    def start_rts(self):
        if self.acquiring or self.reconstructing or self.session is None:
            return
        path = self.reference_path.get().strip()
        wgs84 = self.reference_coordinates.get() == "WGS84"
        session = self.session
        self.reconstructing = True
        self.status.set("正在执行离线 RTS")
        self._sync_buttons()

        def worker():
            start = monotonic()
            try:
                columns = WGS84_COLUMNS if wgs84 else ENU_COLUMNS
                reference = read_track(Path(path), columns) if path else None
                result = session.reconstruct(reference, wgs84_reference=wgs84)
                self.events.put(("rts", (result, monotonic() - start)))
            except (OSError, ValueError, np.linalg.LinAlgError) as error:
                self.events.put(("rts_error", str(error)))

        Thread(target=worker, daemon=True).start()

    def _handle_event(self, kind, payload):
        session = self.session
        if kind == "epoch":
            if payload.row is not None:
                session.append_epoch(payload.row)
            self.parser_failures = payload.bad_checksum + payload.malformed
            self.late_frames = payload.late
            self.dirty = True
        elif kind == "error":
            self.status.set(payload)
        elif kind == "finished":
            session.finish()
            self.acquiring = False
            self.serial_active = False
            self.elapsed_s = monotonic() - self.started_s
            if self.status.get().startswith(("正在", "串口接收")):
                self.status.set("接收结束 · 可运行离线 RTS" if session.origin is not None
                                else "接收结束 · 无有效定位")
            self.dirty = True
            self._sync_buttons()
        elif kind in ("rts", "rts_error"):
            self.reconstructing = False
            if kind == "rts":
                self.result, duration = payload
                self.status.set("RTS 还原完成")
                self._show_accuracy(self.result, duration)
                self.dirty = True
            else:
                self.status.set(payload)
            self._sync_buttons()

    def _poll(self):
        try:
            for _ in range(60):
                kind, payload = self.events.get_nowait()
                self._handle_event(kind, payload)
        except Empty:
            pass
        except (ValueError, np.linalg.LinAlgError) as error:
            self.stop()
            self.status.set(str(error))
        if self.acquiring and self.serial_active:
            self.session.check_link()
        self._show_live()
        if self.dirty:
            self._draw()
            self.dirty = False
        self.root.after(70, self._poll)

    def _show_live(self):
        session = self.session
        if session is None:
            return
        total = len(session.t)
        fixes = total - session.missing_count
        coverage = f"{100 * fixes / total:.1f}% · {fixes}/{total}" if total else "—"
        state = ("接收超时" if session.link_lost else "有效定位" if session.locked
                 else "失锁" if session.locked is False else "等待定位")
        quality = session.latest_quality

        def value(name, pattern):
            result = quality.get(name)
            return "—" if result is None else format(result, pattern)

        values = (state, coverage,
                  f"{value('satellites_used', '.0f')} / {value('hdop', '.2f')}",
                  f"{session.quality_count + session.jump_count}")
        for label, text in zip(self.card_values, values):
            label.configure(text=text)
        elapsed = monotonic() - self.started_s if self.acquiring else self.elapsed_s
        pending = total - len(session.online)
        max_hdop = "停用" if self.args.max_hdop is None else f"{self.args.max_hdop:g}"
        self.live_metrics.configure(
            text=f"会话耗时 {elapsed:.1f} s · 待确认 {pending} 点\n"
                 f"可见卫星 {value('satellites_in_view', '.0f')} · VDOP {value('vdop', '.2f')}\n"
                 f"平均 SNR {value('snr_mean_dbhz', '.1f')} · HDOP 门限 {max_hdop}\n"
                 f"失锁 {session.missing_count} · 跳点 {session.jump_count} · 质量 {session.quality_count}\n"
                 f"坏报文 {self.parser_failures} · 滞后 {self.late_frames}",
        )
        if len(session.alerts) != self.event_count:
            self.event_count = len(session.alerts)
            self.alert_list.delete(0, tk.END)
            # 前视确认的跳点按发现顺序显示，行内时间为对应观测时刻。
            for alert in reversed(session.alerts[-30:]):
                relative = alert.time_s - session.t[0] if session.t and alert.time_s is not None else 0
                self.alert_list.insert(tk.END, f"{relative:6.1f}s  {alert.kind}")
            self.alert_list.bind("<Double-Button-1>", self._show_alert)

    def _show_alert(self, _event):
        selected = self.alert_list.curselection()
        if selected:
            self.status.set(self.session.alerts[-1 - selected[0]].message)

    def _show_accuracy(self, result: OfflineResult, duration: float):
        rows = {stage: metrics for scope, stage, *metrics in result.metrics if scope == "common"}
        if not rows or not rows["rts"][0]:
            text = "已还原轨迹。选用同一时间基准的参考 CSV 后可查看误差。"
        else:
            samples, total, coverage, rmse, maximum, cep50, cep95, overlap = rows["rts"]
            text = (f"共同参考历元 {samples}/{total}（{coverage:.1f}%）\n"
                    f"原始 / Kalman / RTS 三维 RMSE\n"
                    f"{rows['raw'][3]:.2f} / {rows['kalman'][3]:.2f} / {rmse:.2f} m\n"
                    f"RTS 最大误差 {maximum:.2f} m\n"
                    f"CEP50 / CEP95  {cep50:.2f} / {cep95:.2f} m\n"
                    f"重合度 {overlap:.1f}%")
        self.offline_metrics.configure(text=f"{text}\n计算耗时 {duration:.2f} s")

    def _draw(self):
        session = self.session
        if session is None:
            return
        result = self.result
        lines = (
            (self.raw_line, session.raw[-2500:] if result is None else result.stages["raw"].xyz),
            (self.live_line, session.online[-2500:] if result is None else session.online),
            (self.rts_line, [] if result is None else result.stages["rts"].xyz),
            (self.truth_line, [] if result is None or result.reference is None else result.reference.xyz),
        )
        for plot, points in lines:
            xyz = np.asarray(points, dtype=float).reshape((-1, 3))
            plot.set_data(xyz[:, 0], xyz[:, 1])
        self.axis.relim()
        self.axis.autoscale_view()
        self.canvas.draw_idle()


def launch_monitor(args, parameters: dict[str, float]):
    """启动桌面监管窗口。"""
    try:
        root = tk.Tk()
    except tk.TclError as error:
        raise RuntimeError(f"无法打开桌面窗口。{error}") from error
    MonitorWindow(root, args, parameters)
    root.mainloop()
