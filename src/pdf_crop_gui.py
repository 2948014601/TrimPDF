from __future__ import annotations

import argparse
import ctypes
import math
import os
from pathlib import Path
import queue
import tempfile
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

try:
    import fitz
except ImportError as exc:  # pragma: no cover - depends on local installation
    fitz = None
    PYMUPDF_IMPORT_ERROR = exc
else:
    PYMUPDF_IMPORT_ERROR = None

try:
    from PIL import Image, ImageTk
except ImportError as exc:  # pragma: no cover - depends on local installation
    Image = None
    ImageTk = None
    PILLOW_IMPORT_ERROR = exc
else:
    PILLOW_IMPORT_ERROR = None

try:
    from pypdf import PdfReader, PdfWriter
except ImportError as exc:  # pragma: no cover - depends on local installation
    PdfReader = None
    PdfWriter = None
    PYPDF_IMPORT_ERROR = exc
else:
    PYPDF_IMPORT_ERROR = None

try:
    from tkinterdnd2 import DND_FILES, TkinterDnD
except ImportError:
    DND_FILES = None
    TkinterDnD = None


POINTS_PER_MM = 72.0 / 25.4
MIN_SELECTION_FRACTION = 0.002
PREVIEW_SUPERSAMPLE = 2.0
MAX_PREVIEW_PIXELS = 18_000_000
CropRect = tuple[float, float, float, float]

COLORS = {
    "window": "#eef2f7",
    "surface": "#ffffff",
    "surface_alt": "#f8fafc",
    "border": "#dbe3ee",
    "text": "#172033",
    "muted": "#64748b",
    "header": "#172554",
    "header_muted": "#c7d2fe",
    "accent": "#2563eb",
    "accent_hover": "#1d4ed8",
    "accent_pressed": "#1e40af",
    "accent_soft": "#dbeafe",
    "canvas": "#18202d",
    "canvas_text": "#dbe5f1",
    "selection": "#22d3ee",
}


class PdfCropError(RuntimeError):
    """Raised when a PDF cannot be opened, cropped, or written."""


def enable_windows_dpi_awareness() -> None:
    """Prevent Windows from bitmap-scaling Tk, which makes PDF previews blurry."""

    if os.name != "nt":
        return
    try:
        set_context = ctypes.windll.user32.SetProcessDpiAwarenessContext
        set_context.argtypes = (ctypes.c_void_p,)
        set_context.restype = ctypes.c_bool
        if set_context(ctypes.c_void_p(-4)):
            return
    except (AttributeError, OSError):
        pass
    try:
        if ctypes.windll.shcore.SetProcessDpiAwareness(2) == 0:
            return
    except (AttributeError, OSError):
        pass
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except (AttributeError, OSError):
        pass


def require_dependencies() -> None:
    if PYMUPDF_IMPORT_ERROR is not None:
        raise PdfCropError(
            "缺少 PyMuPDF。请执行：python -m pip install PyMuPDF"
        ) from PYMUPDF_IMPORT_ERROR
    if PILLOW_IMPORT_ERROR is not None:
        raise PdfCropError(
            "缺少 Pillow。请执行：python -m pip install Pillow"
        ) from PILLOW_IMPORT_ERROR
    if PYPDF_IMPORT_ERROR is not None:
        raise PdfCropError(
            "缺少 pypdf。请执行：python -m pip install pypdf"
        ) from PYPDF_IMPORT_ERROR


def validate_pdf_path(value: str | os.PathLike[str]) -> Path:
    path = Path(value).expanduser().resolve()
    if not path.is_file():
        raise PdfCropError(f"PDF 文件不存在：{path}")
    if path.suffix.lower() != ".pdf":
        raise PdfCropError("请选择 PDF 文件。")
    return path


def normalize_crop_rect(rect: CropRect) -> CropRect:
    x0, y0, x1, y1 = (float(value) for value in rect)
    left, right = sorted((max(0.0, min(1.0, x0)), max(0.0, min(1.0, x1))))
    top, bottom = sorted((max(0.0, min(1.0, y0)), max(0.0, min(1.0, y1))))
    if right - left < MIN_SELECTION_FRACTION:
        raise PdfCropError("裁剪框太窄，请重新框选。")
    if bottom - top < MIN_SELECTION_FRACTION:
        raise PdfCropError("裁剪框太矮，请重新框选。")
    return left, top, right, bottom


def normalized_rect_to_pdf_box(page, rect: CropRect) -> tuple[float, float, float, float]:
    """Map a displayed, top-left normalized rectangle to PDF user space."""

    u0, v0, u1, v1 = normalize_crop_rect(rect)
    source = page.cropbox
    left = float(source.left)
    bottom = float(source.bottom)
    right = float(source.right)
    top = float(source.top)
    width = right - left
    height = top - bottom
    rotation = int(page.get("/Rotate", 0) or 0) % 360

    if rotation == 0:
        new_left = left + u0 * width
        new_right = left + u1 * width
        new_bottom = top - v1 * height
        new_top = top - v0 * height
    elif rotation == 90:
        new_left = left + v0 * width
        new_right = left + v1 * width
        new_bottom = bottom + u0 * height
        new_top = bottom + u1 * height
    elif rotation == 180:
        new_left = left + (1.0 - u1) * width
        new_right = left + (1.0 - u0) * width
        new_bottom = bottom + v0 * height
        new_top = bottom + v1 * height
    elif rotation == 270:
        new_left = left + (1.0 - v1) * width
        new_right = left + (1.0 - v0) * width
        new_bottom = top - u1 * height
        new_top = top - u0 * height
    else:
        raise PdfCropError(f"不支持页面旋转角度：{rotation}°")

    if new_right <= new_left or new_top <= new_bottom:
        raise PdfCropError("裁剪结果页面尺寸无效。")
    return new_left, new_bottom, new_right, new_top


def crop_pdf(
    source_path: str | os.PathLike[str],
    output_path: str | os.PathLike[str],
    crops: dict[int, CropRect],
    *,
    apply_all_rect: CropRect | None = None,
    password: str | None = None,
) -> Path:
    """Write a cropped copy while preserving the source PDF."""

    require_dependencies()
    source = validate_pdf_path(source_path)
    destination = Path(output_path).expanduser().resolve()
    if destination.suffix.lower() != ".pdf":
        destination = destination.with_suffix(".pdf")
    if destination == source:
        raise PdfCropError("输出文件不能覆盖原 PDF，请选择新的文件名。")
    destination.parent.mkdir(parents=True, exist_ok=True)

    temporary_path: Path | None = None
    try:
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=f".{destination.stem}-",
            suffix=".pdf",
            dir=destination.parent,
        )
        os.close(descriptor)
        temporary_path = Path(temporary_name)

        with source.open("rb") as source_handle:
            reader = PdfReader(source_handle)
            if reader.is_encrypted:
                if not password or not reader.decrypt(password):
                    raise PdfCropError("PDF 密码不正确，无法保存裁剪结果。")

            writer = PdfWriter()
            writer.clone_document_from_reader(reader)
            page_count = len(writer.pages)
            for page_index, output_page in enumerate(writer.pages):
                rect = apply_all_rect if apply_all_rect is not None else crops.get(page_index)
                if rect is None:
                    continue
                new_left, new_bottom, new_right, new_top = normalized_rect_to_pdf_box(
                    output_page,
                    rect,
                )
                for box_name in (
                    "mediabox",
                    "cropbox",
                    "bleedbox",
                    "trimbox",
                    "artbox",
                ):
                    box = getattr(output_page, box_name)
                    box.lower_left = (new_left, new_bottom)
                    box.upper_right = (new_right, new_top)

            with temporary_path.open("wb") as output_handle:
                writer.write(output_handle)

        with temporary_path.open("rb") as check_handle:
            check_reader = PdfReader(check_handle)
            if len(check_reader.pages) != page_count:
                raise PdfCropError("保存后的 PDF 页数发生变化，已取消输出。")

        os.replace(temporary_path, destination)
        temporary_path = None
        return destination
    except PdfCropError:
        raise
    except Exception as exc:
        raise PdfCropError(f"保存裁剪 PDF 失败：{exc}") from exc
    finally:
        if temporary_path is not None:
            try:
                temporary_path.unlink(missing_ok=True)
            except OSError:
                pass


class PdfCropGui:
    def __init__(self, root: tk.Tk, safe_drop_available: bool) -> None:
        require_dependencies()
        self.root = root
        self.safe_drop_available = safe_drop_available
        self.document = None
        self.current_file: Path | None = None
        self.password: str | None = None
        self.current_page = 0
        self.crop_rects: dict[int, CropRect] = {}
        self.busy = False

        self.page_photo = None
        self.image_bounds: tuple[float, float, float, float] | None = None
        self.page_display_points: tuple[float, float] | None = None
        self.drag_start: tuple[float, float] | None = None
        self.drag_previous: CropRect | None = None
        self.drag_mode: str | None = None
        self.resize_after_id: str | None = None
        self.margin_after_id: str | None = None
        self.updating_margin_fields = False
        self.export_queue: queue.Queue[tuple[bool, object]] = queue.Queue()
        self.margin_inputs: list[ttk.Entry] = []
        self.margin_step_buttons: list[ttk.Button] = []

        self.file_var = tk.StringVar()
        self.output_var = tk.StringVar()
        self.page_var = tk.StringVar(value="1")
        self.page_label_var = tk.StringVar(value="尚未载入 PDF")
        self.page_size_var = tk.StringVar(value="-")
        self.preview_render_info_var = tk.StringVar(value="高清预览将在载入 PDF 后启用")
        self.status_var = tk.StringVar(value="请拖入或选择一个 PDF 文件。")
        self.apply_all_var = tk.BooleanVar(value=False)
        self.margin_vars = {
            "left": tk.StringVar(value="0.00"),
            "top": tk.StringVar(value="0.00"),
            "right": tk.StringVar(value="0.00"),
            "bottom": tk.StringVar(value="0.00"),
        }

        self._build_window()
        for variable in self.margin_vars.values():
            variable.trace_add("write", self._on_margin_value_changed)
        self._configure_file_drop()

    def _configure_styles(self) -> None:
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass

        base_font = ("Microsoft YaHei UI", 10)
        style.configure(".", font=base_font)
        style.configure("Window.TFrame", background=COLORS["window"])
        style.configure("Card.TFrame", background=COLORS["surface"])
        style.configure("Header.TFrame", background=COLORS["header"])
        style.configure(
            "HeaderTitle.TLabel",
            background=COLORS["header"],
            foreground="#ffffff",
            font=("Microsoft YaHei UI", 20, "bold"),
        )
        style.configure(
            "HeaderSubtitle.TLabel",
            background=COLORS["header"],
            foreground=COLORS["header_muted"],
            font=("Microsoft YaHei UI", 10),
        )
        style.configure(
            "Badge.TLabel",
            background="#243876",
            foreground="#dbeafe",
            font=("Microsoft YaHei UI", 9, "bold"),
            padding=(11, 6),
        )
        style.configure(
            "Body.TLabel",
            background=COLORS["surface"],
            foreground=COLORS["text"],
        )
        style.configure(
            "Muted.TLabel",
            background=COLORS["surface"],
            foreground=COLORS["muted"],
        )
        style.configure(
            "SectionTitle.TLabel",
            background=COLORS["surface"],
            foreground=COLORS["text"],
            font=("Microsoft YaHei UI", 11, "bold"),
        )
        style.configure(
            "Section.TLabelframe",
            background=COLORS["surface"],
            bordercolor=COLORS["border"],
            borderwidth=1,
            relief="solid",
        )
        style.configure(
            "Section.TLabelframe.Label",
            background=COLORS["surface"],
            foreground=COLORS["text"],
            font=("Microsoft YaHei UI", 10, "bold"),
        )
        style.configure(
            "Field.TEntry",
            fieldbackground=COLORS["surface_alt"],
            foreground=COLORS["text"],
            bordercolor=COLORS["border"],
            lightcolor=COLORS["border"],
            darkcolor=COLORS["border"],
            padding=(8, 7),
        )
        style.map(
            "Field.TEntry",
            bordercolor=[("focus", COLORS["accent"])],
            lightcolor=[("focus", COLORS["accent"])],
            darkcolor=[("focus", COLORS["accent"])],
        )
        style.configure(
            "Margin.TEntry",
            fieldbackground=COLORS["surface_alt"],
            foreground=COLORS["text"],
            bordercolor=COLORS["border"],
            lightcolor=COLORS["border"],
            darkcolor=COLORS["border"],
            padding=(8, 5),
            font=("Microsoft YaHei UI", 11),
        )
        style.map(
            "Margin.TEntry",
            bordercolor=[("focus", COLORS["accent"])],
            fieldbackground=[("disabled", "#f1f5f9")],
            foreground=[("disabled", "#94a3b8")],
        )
        style.configure(
            "Stepper.TButton",
            background=COLORS["accent_soft"],
            foreground=COLORS["accent_pressed"],
            bordercolor="#93c5fd",
            borderwidth=1,
            padding=(5, 4),
            relief="flat",
            font=("Microsoft YaHei UI", 12, "bold"),
        )
        style.map(
            "Stepper.TButton",
            background=[
                ("active", COLORS["accent"]),
                ("pressed", COLORS["accent_pressed"]),
                ("disabled", "#e2e8f0"),
            ],
            foreground=[
                ("active", "#ffffff"),
                ("pressed", "#ffffff"),
                ("disabled", "#94a3b8"),
            ],
            bordercolor=[
                ("active", COLORS["accent"]),
                ("pressed", COLORS["accent_pressed"]),
                ("disabled", "#cbd5e1"),
            ],
        )
        style.configure(
            "Modern.TCombobox",
            fieldbackground=COLORS["surface_alt"],
            background=COLORS["surface_alt"],
            foreground=COLORS["text"],
            bordercolor=COLORS["border"],
            arrowcolor=COLORS["muted"],
            padding=(6, 5),
        )
        style.map(
            "Modern.TCombobox",
            fieldbackground=[("readonly", COLORS["surface_alt"])],
            selectbackground=[("readonly", COLORS["surface_alt"])],
            selectforeground=[("readonly", COLORS["text"])],
            bordercolor=[("focus", COLORS["accent"])],
        )
        style.configure(
            "Secondary.TButton",
            background=COLORS["surface_alt"],
            foreground=COLORS["text"],
            bordercolor=COLORS["border"],
            borderwidth=1,
            padding=(12, 8),
            relief="flat",
        )
        style.map(
            "Secondary.TButton",
            background=[("active", COLORS["accent_soft"]), ("pressed", "#bfdbfe")],
            bordercolor=[("active", "#93c5fd"), ("focus", COLORS["accent"])],
            foreground=[("disabled", "#94a3b8")],
        )
        style.configure(
            "Compact.TButton",
            background=COLORS["surface_alt"],
            foreground=COLORS["text"],
            bordercolor=COLORS["border"],
            borderwidth=1,
            padding=(8, 5),
            relief="flat",
        )
        style.map(
            "Compact.TButton",
            background=[("active", COLORS["accent_soft"]), ("pressed", "#bfdbfe")],
            bordercolor=[("active", "#93c5fd"), ("focus", COLORS["accent"])],
            foreground=[("disabled", "#94a3b8")],
        )
        style.configure(
            "Accent.TButton",
            background=COLORS["accent"],
            foreground="#ffffff",
            bordercolor=COLORS["accent"],
            borderwidth=1,
            padding=(15, 9),
            relief="flat",
            font=("Microsoft YaHei UI", 10, "bold"),
        )
        style.map(
            "Accent.TButton",
            background=[
                ("active", COLORS["accent_hover"]),
                ("pressed", COLORS["accent_pressed"]),
                ("disabled", "#93c5fd"),
            ],
            bordercolor=[
                ("active", COLORS["accent_hover"]),
                ("pressed", COLORS["accent_pressed"]),
                ("disabled", "#93c5fd"),
            ],
            foreground=[("disabled", "#eff6ff")],
        )
        style.configure(
            "Modern.TCheckbutton",
            background=COLORS["surface"],
            foreground=COLORS["text"],
            padding=(0, 3),
        )
        style.map(
            "Modern.TCheckbutton",
            background=[("active", COLORS["surface"])],
            foreground=[("disabled", "#94a3b8")],
        )
        style.configure(
            "Status.TLabel",
            background=COLORS["surface"],
            foreground=COLORS["muted"],
            padding=(14, 7),
        )
        style.configure("TPanedwindow", background=COLORS["window"], sashwidth=5)

    def _configure_window_geometry(self) -> None:
        screen_width = max(800, self.root.winfo_screenwidth())
        screen_height = max(650, self.root.winfo_screenheight())
        window_width = min(1240, max(900, int(screen_width * 0.88)))
        window_height = min(840, max(650, int(screen_height * 0.86)))
        window_width = min(window_width, max(780, screen_width - 40))
        window_height = min(window_height, max(620, screen_height - 80))
        offset_x = max(0, (screen_width - window_width) // 2)
        offset_y = max(0, (screen_height - window_height) // 2)
        self.root.geometry(f"{window_width}x{window_height}+{offset_x}+{offset_y}")
        self.root.minsize(
            min(920, max(780, screen_width - 80)),
            min(680, max(600, screen_height - 100)),
        )

    def _build_window(self) -> None:
        self.root.title("PDF 手动裁边工具 V2")
        self._configure_window_geometry()
        self.root.configure(background=COLORS["window"])
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self._configure_styles()

        container = ttk.Frame(self.root, style="Window.TFrame", padding=(18, 16, 18, 12))
        container.pack(fill="both", expand=True)
        container.columnconfigure(0, weight=1)
        container.rowconfigure(2, weight=1)

        header = ttk.Frame(container, style="Header.TFrame", padding=(22, 17))
        header.grid(row=0, column=0, sticky="ew", pady=(0, 12))
        header.columnconfigure(0, weight=1)
        ttk.Label(
            header,
            text="PDF 手动裁边",
            style="HeaderTitle.TLabel",
        ).grid(row=0, column=0, sticky="w")
        ttk.Label(
            header,
            text="框选保留区域，实时调整四边尺寸，原文件始终保留",
            style="HeaderSubtitle.TLabel",
        ).grid(row=1, column=0, sticky="w", pady=(4, 0))
        ttk.Label(
            header,
            text="V2 · 高清预览",
            style="Badge.TLabel",
        ).grid(row=0, column=1, rowspan=2, sticky="e", padx=(20, 0))

        file_row = ttk.Frame(container, style="Card.TFrame", padding=(14, 11))
        file_row.grid(row=1, column=0, sticky="ew", pady=(0, 12))
        file_row.columnconfigure(1, weight=1)
        ttk.Label(file_row, text="源 PDF", style="SectionTitle.TLabel").grid(
            row=0,
            column=0,
            sticky="w",
            padx=(0, 12),
        )
        self.file_entry = ttk.Entry(
            file_row,
            textvariable=self.file_var,
            state="readonly",
            style="Field.TEntry",
        )
        self.file_entry.grid(row=0, column=1, sticky="ew")
        self.open_button = ttk.Button(
            file_row,
            text="打开 PDF…",
            command=self.choose_file,
            style="Secondary.TButton",
        )
        self.open_button.grid(row=0, column=2, padx=(10, 0))

        main = ttk.Panedwindow(container, orient="horizontal")
        main.grid(row=2, column=0, sticky="nsew")

        control_panel = ttk.Frame(
            main,
            style="Window.TFrame",
            padding=(0, 0, 12, 0),
            width=310,
        )
        preview_panel = ttk.Frame(main, style="Card.TFrame", padding=1)
        main.add(control_panel, weight=0)
        main.add(preview_panel, weight=1)

        page_frame = ttk.LabelFrame(
            control_panel,
            text="页面",
            style="Section.TLabelframe",
            padding=8,
        )
        page_frame.pack(fill="x")
        page_nav = ttk.Frame(page_frame, style="Card.TFrame")
        page_nav.pack(fill="x")
        for column in range(3):
            page_nav.columnconfigure(column, weight=1)
        self.previous_button = ttk.Button(
            page_nav,
            text="← 上一页",
            command=lambda: self.change_page(self.current_page - 1),
            state="disabled",
            style="Compact.TButton",
        )
        self.previous_button.grid(row=0, column=0, sticky="ew")
        self.page_combo = ttk.Combobox(
            page_nav,
            textvariable=self.page_var,
            state="disabled",
            width=6,
            justify="center",
            style="Modern.TCombobox",
        )
        self.page_combo.grid(row=0, column=1, sticky="ew", padx=8)
        self.page_combo.bind("<<ComboboxSelected>>", self._on_page_combo)
        self.next_button = ttk.Button(
            page_nav,
            text="下一页 →",
            command=lambda: self.change_page(self.current_page + 1),
            state="disabled",
            style="Compact.TButton",
        )
        self.next_button.grid(row=0, column=2, sticky="ew")
        page_meta = ttk.Frame(page_frame, style="Card.TFrame")
        page_meta.pack(fill="x", pady=(7, 0))
        ttk.Label(
            page_meta,
            textvariable=self.page_label_var,
            style="Body.TLabel",
            font=("Microsoft YaHei UI", 10, "bold"),
        ).pack(side="left")
        ttk.Label(
            page_meta,
            textvariable=self.page_size_var,
            style="Muted.TLabel",
            font=("Microsoft YaHei UI", 9),
        ).pack(side="right", padx=(8, 0))

        margin_frame = ttk.LabelFrame(
            control_panel,
            text="四边裁切量（mm）",
            style="Section.TLabelframe",
            padding=(10, 8),
        )
        margin_frame.pack(fill="x", pady=(12, 0))
        labels = (("left", "左"), ("top", "上"), ("right", "右"), ("bottom", "下"))
        for row, (key, label) in enumerate(labels):
            ttk.Label(
                margin_frame,
                text=f"{label}：",
                width=5,
                style="Body.TLabel",
            ).grid(row=row, column=0, sticky="w", pady=2)
            value_control = ttk.Frame(margin_frame, style="Card.TFrame")
            value_control.grid(row=row, column=1, sticky="ew", pady=2)
            value_control.columnconfigure(0, weight=1)
            margin_input = ttk.Entry(
                value_control,
                textvariable=self.margin_vars[key],
                state="disabled",
                justify="right",
                style="Margin.TEntry",
            )
            margin_input.grid(row=0, column=0, sticky="ew")
            margin_input.bind("<Return>", lambda _event: self.apply_margin_values())
            margin_input.bind(
                "<Down>",
                lambda _event, name=key: self._step_margin(name, -0.5),
            )
            margin_input.bind(
                "<Up>",
                lambda _event, name=key: self._step_margin(name, 0.5),
            )
            decrease_button = ttk.Button(
                value_control,
                text="−",
                width=3,
                command=lambda name=key: self._step_margin(name, -0.5),
                state="disabled",
                style="Stepper.TButton",
            )
            decrease_button.grid(row=0, column=1, sticky="ns", padx=(6, 3))
            increase_button = ttk.Button(
                value_control,
                text="＋",
                width=3,
                command=lambda name=key: self._step_margin(name, 0.5),
                state="disabled",
                style="Stepper.TButton",
            )
            increase_button.grid(row=0, column=2, sticky="ns")
            self.margin_inputs.append(margin_input)
            self.margin_step_buttons.extend((decrease_button, increase_button))
        margin_frame.columnconfigure(1, weight=1)
        self.apply_values_button = ttk.Button(
            margin_frame,
            text="应用精确数值",
            command=self.apply_margin_values,
            state="disabled",
            style="Compact.TButton",
        )
        self.apply_values_button.grid(
            row=4,
            column=0,
            columnspan=2,
            sticky="ew",
            pady=(7, 0),
        )

        options_frame = ttk.Frame(control_panel, style="Card.TFrame", padding=(10, 7))
        options_frame.pack(fill="x", pady=(10, 0))
        options_frame.columnconfigure(0, weight=1)
        self.apply_all_check = ttk.Checkbutton(
            options_frame,
            text="将本页比例应用到全部页面",
            variable=self.apply_all_var,
            state="disabled",
            style="Modern.TCheckbutton",
        )
        self.apply_all_check.grid(row=0, column=0, sticky="w")
        self.reset_button = ttk.Button(
            options_frame,
            text="重置本页",
            command=self.reset_current_crop,
            state="disabled",
            style="Compact.TButton",
        )
        self.reset_button.grid(row=0, column=1, sticky="e", padx=(8, 0))

        preview_header = ttk.Frame(preview_panel, style="Card.TFrame", padding=(14, 11))
        preview_header.pack(fill="x")
        preview_header.columnconfigure(0, weight=1)
        ttk.Label(
            preview_header,
            text="页面预览",
            style="SectionTitle.TLabel",
        ).grid(row=0, column=0, sticky="w")
        ttk.Label(
            preview_header,
            textvariable=self.preview_render_info_var,
            style="Muted.TLabel",
        ).grid(row=0, column=1, sticky="e", padx=(12, 0))

        canvas_shell = tk.Frame(
            preview_panel,
            background=COLORS["border"],
            padx=1,
            pady=1,
            bd=0,
        )
        canvas_shell.pack(fill="both", expand=True, padx=12, pady=(0, 12))
        self.canvas = tk.Canvas(
            canvas_shell,
            background=COLORS["canvas"],
            highlightthickness=0,
            cursor="crosshair",
        )
        self.canvas.pack(fill="both", expand=True)
        self.canvas.create_text(
            400,
            280,
            text="拖入 PDF\n或点击上方“打开 PDF”",
            fill=COLORS["canvas_text"],
            font=("Microsoft YaHei UI", 15, "bold"),
            justify="center",
            tags=("placeholder",),
        )
        self.canvas.bind("<ButtonPress-1>", self._on_drag_start)
        self.canvas.bind("<B1-Motion>", self._on_drag_motion)
        self.canvas.bind("<ButtonRelease-1>", self._on_drag_end)
        self.canvas.bind("<Motion>", self._on_pointer_motion)
        self.canvas.bind("<Leave>", self._on_pointer_leave)
        self.canvas.bind("<Configure>", self._on_canvas_resize)

        output_row = ttk.Frame(container, style="Card.TFrame", padding=(14, 11))
        output_row.grid(row=3, column=0, sticky="ew", pady=(12, 0))
        output_row.columnconfigure(1, weight=1)
        ttk.Label(output_row, text="输出文件", style="SectionTitle.TLabel").grid(
            row=0,
            column=0,
            sticky="w",
            padx=(0, 12),
        )
        self.output_entry = ttk.Entry(
            output_row,
            textvariable=self.output_var,
            style="Field.TEntry",
        )
        self.output_entry.grid(row=0, column=1, sticky="ew")
        self.output_button = ttk.Button(
            output_row,
            text="选择位置…",
            command=self.choose_output,
            state="disabled",
            style="Secondary.TButton",
        )
        self.output_button.grid(row=0, column=2, padx=(10, 0))
        self.save_button = ttk.Button(
            output_row,
            text="保存裁剪后的 PDF",
            style="Accent.TButton",
            command=self.save_pdf,
            state="disabled",
        )
        self.save_button.grid(row=0, column=3, padx=(10, 0))

        status_frame = ttk.Frame(self.root, style="Card.TFrame")
        status_frame.pack(side="bottom", fill="x")
        ttk.Separator(status_frame).pack(fill="x")
        ttk.Label(
            status_frame,
            textvariable=self.status_var,
            anchor="w",
            style="Status.TLabel",
        ).pack(fill="x")

        self.root.bind("<Control-o>", lambda _event: self.choose_file())
        self.root.bind("<Control-s>", lambda _event: self.save_pdf())
        self.root.bind("<Left>", lambda _event: self.change_page(self.current_page - 1))
        self.root.bind("<Right>", lambda _event: self.change_page(self.current_page + 1))
        self.root.bind("<Delete>", lambda _event: self.reset_current_crop())

    def _configure_file_drop(self) -> None:
        if not self.safe_drop_available or DND_FILES is None:
            return
        for widget in (self.root, self.canvas, self.file_entry):
            widget.drop_target_register(DND_FILES)
            widget.dnd_bind("<<Drop>>", self._on_file_drop)

    def _on_file_drop(self, event) -> None:
        if self.busy:
            return
        try:
            paths = list(self.root.tk.splitlist(event.data))
        except tk.TclError:
            paths = [event.data.strip().strip("{}")]
        pdf_paths = [path for path in paths if Path(path).suffix.lower() == ".pdf"]
        if not pdf_paths:
            messagebox.showwarning("文件类型不支持", "请拖入一个 PDF 文件。", parent=self.root)
            return
        self.load_pdf(pdf_paths[0])

    def choose_file(self) -> None:
        if self.busy:
            return
        path = filedialog.askopenfilename(
            parent=self.root,
            title="选择要裁边的 PDF",
            filetypes=(("PDF 文件", "*.pdf"), ("所有文件", "*.*")),
        )
        if path:
            self.load_pdf(path)

    def load_pdf(self, value: str | os.PathLike[str]) -> None:
        self._cancel_pending_margin_update()
        try:
            source = validate_pdf_path(value)
            document = fitz.open(str(source))
            password = None
            if document.needs_pass:
                password = simpledialog.askstring(
                    "PDF 密码",
                    "该 PDF 已加密，请输入打开密码：",
                    parent=self.root,
                    show="*",
                )
                if not password or not document.authenticate(password):
                    document.close()
                    raise PdfCropError("PDF 密码不正确。")
            if document.page_count < 1:
                document.close()
                raise PdfCropError("PDF 没有可显示的页面。")
        except Exception as exc:
            messagebox.showerror("无法打开 PDF", str(exc), parent=self.root)
            return

        if self.document is not None:
            try:
                self.document.close()
            except Exception:
                pass
        self.document = document
        self.current_file = source
        self.password = password
        self.current_page = 0
        self.crop_rects.clear()
        self.file_var.set(str(source))
        self.output_var.set(str(source.with_name(f"{source.stem}_裁边.pdf")))
        self.page_combo.configure(
            values=[str(index) for index in range(1, document.page_count + 1)],
            state="readonly",
        )
        self.output_button.configure(state="normal")
        self.save_button.configure(state="normal")
        self.apply_values_button.configure(state="normal")
        self.reset_button.configure(state="normal")
        self.apply_all_check.configure(state="normal")
        for margin_input in self.margin_inputs:
            margin_input.configure(state="normal")
        for button in self.margin_step_buttons:
            button.configure(state="normal")
        self.status_var.set(f"已载入 {document.page_count} 页；请拖动鼠标框选保留区域。")
        self.render_current_page()

    def _on_page_combo(self, _event=None) -> None:
        try:
            index = int(self.page_var.get()) - 1
        except ValueError:
            return
        self.change_page(index)

    def change_page(self, index: int) -> None:
        if self.document is None or self.busy:
            return
        self._flush_pending_margin_update()
        index = max(0, min(self.document.page_count - 1, int(index)))
        if index == self.current_page and self.page_photo is not None:
            return
        self.current_page = index
        self.render_current_page()

    def render_current_page(self) -> None:
        if self.document is None:
            return
        try:
            page = self.document.load_page(self.current_page)
            page_rect = page.rect
            canvas_width = max(320, self.canvas.winfo_width())
            canvas_height = max(320, self.canvas.winfo_height())
            available_width = max(100.0, canvas_width - 40.0)
            available_height = max(100.0, canvas_height - 40.0)
            display_scale = min(
                available_width / max(1.0, page_rect.width),
                available_height / max(1.0, page_rect.height),
            )
            target_width = max(1, round(page_rect.width * display_scale))
            target_height = max(1, round(page_rect.height * display_scale))
            target_pixels = max(1, target_width * target_height)
            supersample = min(
                PREVIEW_SUPERSAMPLE,
                math.sqrt(MAX_PREVIEW_PIXELS / target_pixels),
            )
            supersample = max(1.0, supersample)
            render_scale = display_scale * supersample
            pixmap = page.get_pixmap(
                matrix=fitz.Matrix(render_scale, render_scale),
                colorspace=fitz.csRGB,
                alpha=False,
                annots=True,
            )
            image = Image.frombytes(
                "RGB",
                (pixmap.width, pixmap.height),
                pixmap.samples,
            )
            if image.size != (target_width, target_height):
                image = image.resize(
                    (target_width, target_height),
                    Image.Resampling.LANCZOS,
                )
            self.page_photo = ImageTk.PhotoImage(image, master=self.root)
            offset_x = (canvas_width - image.width) / 2.0
            offset_y = (canvas_height - image.height) / 2.0

            self.canvas.delete("all")
            self.canvas.create_image(offset_x, offset_y, anchor="nw", image=self.page_photo)
            self.image_bounds = (
                offset_x,
                offset_y,
                offset_x + image.width,
                offset_y + image.height,
            )
            self.page_display_points = (float(page_rect.width), float(page_rect.height))
            self._draw_crop_overlay()
            self._update_margin_fields()

            page_count = self.document.page_count
            self.page_var.set(str(self.current_page + 1))
            self.page_label_var.set(f"第 {self.current_page + 1} 页 / 共 {page_count} 页")
            width_mm = page_rect.width / POINTS_PER_MM
            height_mm = page_rect.height / POINTS_PER_MM
            self.page_size_var.set(f"{width_mm:.1f} × {height_mm:.1f} mm")
            self.preview_render_info_var.set(
                f"高清渲染 · {target_width} × {target_height} px · {supersample:.1f}× 采样"
            )
            self.previous_button.configure(
                state="normal" if self.current_page > 0 else "disabled"
            )
            self.next_button.configure(
                state="normal" if self.current_page + 1 < page_count else "disabled"
            )
        except Exception as exc:
            self.status_var.set(f"页面预览失败：{exc}")

    def _on_canvas_resize(self, _event=None) -> None:
        if self.document is None:
            if _event is not None:
                self.canvas.coords("placeholder", _event.width / 2.0, _event.height / 2.0)
            return
        if self.resize_after_id is not None:
            self.root.after_cancel(self.resize_after_id)
        self.resize_after_id = self.root.after(120, self._finish_resize)

    def _finish_resize(self) -> None:
        self.resize_after_id = None
        self.render_current_page()

    def _clamp_to_image(self, x: float, y: float) -> tuple[float, float] | None:
        if self.image_bounds is None:
            return None
        left, top, right, bottom = self.image_bounds
        if x < left or x > right or y < top or y > bottom:
            return None
        return max(left, min(right, x)), max(top, min(bottom, y))

    def _canvas_rect_to_normalized(
        self,
        start: tuple[float, float],
        end: tuple[float, float],
    ) -> CropRect:
        if self.image_bounds is None:
            raise PdfCropError("尚未生成页面预览。")
        image_left, image_top, image_right, image_bottom = self.image_bounds
        width = image_right - image_left
        height = image_bottom - image_top
        return normalize_crop_rect(
            (
                (start[0] - image_left) / width,
                (start[1] - image_top) / height,
                (end[0] - image_left) / width,
                (end[1] - image_top) / height,
            )
        )

    def _crop_rect_canvas_coordinates(
        self,
        rect: CropRect | None = None,
    ) -> tuple[float, float, float, float] | None:
        if self.image_bounds is None:
            return None
        if rect is None:
            rect = self.crop_rects.get(self.current_page)
        if rect is None:
            return None
        image_left, image_top, image_right, image_bottom = self.image_bounds
        image_width = image_right - image_left
        image_height = image_bottom - image_top
        return (
            image_left + rect[0] * image_width,
            image_top + rect[1] * image_height,
            image_left + rect[2] * image_width,
            image_top + rect[3] * image_height,
        )

    def _hit_test_crop(self, x: float, y: float) -> str:
        coordinates = self._crop_rect_canvas_coordinates()
        if coordinates is None:
            return "new"
        left, top, right, bottom = coordinates
        tolerance = 10.0
        near_left = abs(x - left) <= tolerance and top - tolerance <= y <= bottom + tolerance
        near_right = abs(x - right) <= tolerance and top - tolerance <= y <= bottom + tolerance
        near_top = abs(y - top) <= tolerance and left - tolerance <= x <= right + tolerance
        near_bottom = abs(y - bottom) <= tolerance and left - tolerance <= x <= right + tolerance

        if near_left and near_top:
            return "nw"
        if near_right and near_top:
            return "ne"
        if near_left and near_bottom:
            return "sw"
        if near_right and near_bottom:
            return "se"
        if near_left:
            return "w"
        if near_right:
            return "e"
        if near_top:
            return "n"
        if near_bottom:
            return "s"
        if left < x < right and top < y < bottom:
            return "move"
        return "new"

    def _set_canvas_cursor(self, mode: str) -> None:
        cursors = {
            "nw": "size_nw_se",
            "se": "size_nw_se",
            "ne": "size_ne_sw",
            "sw": "size_ne_sw",
            "w": "size_we",
            "e": "size_we",
            "n": "size_ns",
            "s": "size_ns",
            "move": "fleur",
            "new": "crosshair",
        }
        try:
            self.canvas.configure(cursor=cursors.get(mode, "crosshair"))
        except tk.TclError:
            self.canvas.configure(cursor="crosshair")

    def _on_pointer_motion(self, event) -> None:
        if self.document is None or self.busy or self.drag_start is not None:
            return
        if self._clamp_to_image(event.x, event.y) is None:
            self._set_canvas_cursor("new")
            return
        self._set_canvas_cursor(self._hit_test_crop(event.x, event.y))

    def _on_pointer_leave(self, _event=None) -> None:
        if self.drag_start is None and not self.busy:
            self._set_canvas_cursor("new")

    def _drag_rect_for_point(self, point: tuple[float, float]) -> CropRect | None:
        if (
            self.drag_start is None
            or self.drag_mode is None
            or self.image_bounds is None
        ):
            return None
        if self.drag_mode == "new":
            try:
                return self._canvas_rect_to_normalized(self.drag_start, point)
            except PdfCropError:
                return None

        if self.drag_previous is None:
            return None
        image_left, image_top, image_right, image_bottom = self.image_bounds
        width = image_right - image_left
        height = image_bottom - image_top
        left, top, right, bottom = self.drag_previous

        if self.drag_mode == "move":
            delta_x = (point[0] - self.drag_start[0]) / width
            delta_y = (point[1] - self.drag_start[1]) / height
            delta_x = max(-left, min(1.0 - right, delta_x))
            delta_y = max(-top, min(1.0 - bottom, delta_y))
            return (
                left + delta_x,
                top + delta_y,
                right + delta_x,
                bottom + delta_y,
            )

        normalized_x = max(0.0, min(1.0, (point[0] - image_left) / width))
        normalized_y = max(0.0, min(1.0, (point[1] - image_top) / height))
        if self.drag_mode in ("nw", "w", "sw"):
            left = min(normalized_x, right - MIN_SELECTION_FRACTION)
        if self.drag_mode in ("ne", "e", "se"):
            right = max(normalized_x, left + MIN_SELECTION_FRACTION)
        if self.drag_mode in ("nw", "n", "ne"):
            top = min(normalized_y, bottom - MIN_SELECTION_FRACTION)
        if self.drag_mode in ("sw", "s", "se"):
            bottom = max(normalized_y, top + MIN_SELECTION_FRACTION)
        return normalize_crop_rect((left, top, right, bottom))

    def _on_drag_start(self, event) -> None:
        if self.document is None or self.busy:
            return
        self._flush_pending_margin_update()
        point = self._clamp_to_image(event.x, event.y)
        if point is None:
            return
        self.drag_start = point
        self.drag_previous = self.crop_rects.get(self.current_page)
        self.drag_mode = self._hit_test_crop(point[0], point[1])
        self._set_canvas_cursor(self.drag_mode)

    def _on_drag_motion(self, event) -> None:
        if self.drag_start is None or self.image_bounds is None:
            return
        left, top, right, bottom = self.image_bounds
        point = (max(left, min(right, event.x)), max(top, min(bottom, event.y)))
        rect = self._drag_rect_for_point(point)
        if rect is None:
            return
        self.crop_rects[self.current_page] = rect
        self._draw_crop_overlay()
        self._update_margin_fields()

    def _on_drag_end(self, event) -> None:
        if self.drag_start is None or self.image_bounds is None:
            return
        left, top, right, bottom = self.image_bounds
        point = (max(left, min(right, event.x)), max(top, min(bottom, event.y)))
        rect = self._drag_rect_for_point(point)
        if rect is None:
            if self.drag_previous is None:
                self.crop_rects.pop(self.current_page, None)
            else:
                self.crop_rects[self.current_page] = self.drag_previous
        else:
            self.crop_rects[self.current_page] = rect
            self.status_var.set(
                f"第 {self.current_page + 1} 页裁剪框已更新；框内区域将被保留。"
            )
        self.drag_start = None
        self.drag_previous = None
        self.drag_mode = None
        self._draw_crop_overlay()
        self._update_margin_fields()
        self._on_pointer_motion(event)

    def _draw_crop_overlay(self) -> None:
        self.canvas.delete("crop_overlay")
        if self.image_bounds is None:
            return
        rect = self.crop_rects.get(self.current_page)
        if rect is None:
            return

        image_left, image_top, image_right, image_bottom = self.image_bounds
        image_width = image_right - image_left
        image_height = image_bottom - image_top
        left = image_left + rect[0] * image_width
        top = image_top + rect[1] * image_height
        right = image_left + rect[2] * image_width
        bottom = image_top + rect[3] * image_height

        shade_options = {
            "fill": "#11151a",
            "stipple": "gray25",
            "outline": "",
            "tags": ("crop_overlay",),
        }
        self.canvas.create_rectangle(image_left, image_top, image_right, top, **shade_options)
        self.canvas.create_rectangle(image_left, bottom, image_right, image_bottom, **shade_options)
        self.canvas.create_rectangle(image_left, top, left, bottom, **shade_options)
        self.canvas.create_rectangle(right, top, image_right, bottom, **shade_options)
        self.canvas.create_rectangle(
            left,
            top,
            right,
            bottom,
            outline=COLORS["selection"],
            width=2,
            tags=("crop_overlay",),
        )
        handles = (
            (left, top, 6),
            ((left + right) / 2.0, top, 4),
            (right, top, 6),
            (left, (top + bottom) / 2.0, 4),
            (right, (top + bottom) / 2.0, 4),
            (left, bottom, 6),
            ((left + right) / 2.0, bottom, 4),
            (right, bottom, 6),
        )
        for x, y, handle_size in handles:
            self.canvas.create_oval(
                x - handle_size,
                y - handle_size,
                x + handle_size,
                y + handle_size,
                fill="#ffffff",
                outline=COLORS["selection"],
                width=2,
                tags=("crop_overlay",),
            )

    def _update_margin_fields(self) -> None:
        if self.page_display_points is None:
            return
        if self.margin_after_id is not None:
            # A page redraw must not overwrite a value the user is still typing.
            return
        rect = self.crop_rects.get(self.current_page)
        if rect is None:
            values = {"left": 0.0, "top": 0.0, "right": 0.0, "bottom": 0.0}
        else:
            width_mm = self.page_display_points[0] / POINTS_PER_MM
            height_mm = self.page_display_points[1] / POINTS_PER_MM
            values = {
                "left": rect[0] * width_mm,
                "top": rect[1] * height_mm,
                "right": (1.0 - rect[2]) * width_mm,
                "bottom": (1.0 - rect[3]) * height_mm,
            }
        self.updating_margin_fields = True
        try:
            for key, value in values.items():
                self.margin_vars[key].set(f"{value:.2f}")
        finally:
            self.updating_margin_fields = False

    def _on_margin_value_changed(self, *_args) -> None:
        if self.updating_margin_fields or self.document is None or self.busy:
            return
        if self.margin_after_id is not None:
            self.root.after_cancel(self.margin_after_id)
        self.margin_after_id = self.root.after(90, self._apply_margin_values_live)

    def _step_margin(self, key: str, delta: float) -> None:
        if self.document is None or self.busy:
            return
        self._cancel_pending_margin_update()
        try:
            current = float(self.margin_vars[key].get().strip().replace(",", "."))
            if not math.isfinite(current):
                raise ValueError
        except (KeyError, ValueError):
            current = 0.0
        self.margin_vars[key].set(f"{max(0.0, current + delta):.2f}")
        self._flush_pending_margin_update()

    def _cancel_pending_margin_update(self) -> None:
        if self.margin_after_id is not None:
            self.root.after_cancel(self.margin_after_id)
            self.margin_after_id = None

    def _flush_pending_margin_update(self) -> None:
        if self.margin_after_id is None:
            return
        self.root.after_cancel(self.margin_after_id)
        self.margin_after_id = None
        self._apply_margin_values(show_errors=False, reformat=False)

    def _apply_margin_values_live(self) -> None:
        self.margin_after_id = None
        self._apply_margin_values(show_errors=False, reformat=False)

    def apply_margin_values(self) -> None:
        self._cancel_pending_margin_update()
        self._apply_margin_values(show_errors=True, reformat=True)

    def _apply_margin_values(self, *, show_errors: bool, reformat: bool) -> bool:
        if self.document is None or self.page_display_points is None or self.busy:
            return False
        try:
            values = {}
            for key, variable in self.margin_vars.items():
                value = float(variable.get().strip().replace(",", "."))
                if not math.isfinite(value) or value < 0.0:
                    raise ValueError
                values[key] = value
            width_mm = self.page_display_points[0] / POINTS_PER_MM
            height_mm = self.page_display_points[1] / POINTS_PER_MM
            if values["left"] + values["right"] >= width_mm:
                raise PdfCropError("左、右裁切量之和必须小于页面宽度。")
            if values["top"] + values["bottom"] >= height_mm:
                raise PdfCropError("上、下裁切量之和必须小于页面高度。")
            rect = normalize_crop_rect(
                (
                    values["left"] / width_mm,
                    values["top"] / height_mm,
                    1.0 - values["right"] / width_mm,
                    1.0 - values["bottom"] / height_mm,
                )
            )
        except (ValueError, PdfCropError) as exc:
            if show_errors:
                detail = str(exc) or "四边裁切量必须是大于或等于 0 的数字。"
                messagebox.showwarning("裁切量无效", detail, parent=self.root)
            return False
        self.crop_rects[self.current_page] = rect
        self._draw_crop_overlay()
        if reformat:
            self._update_margin_fields()
        self.status_var.set(f"第 {self.current_page + 1} 页裁剪框已随数值实时更新。")
        return True

    def reset_current_crop(self) -> None:
        if self.document is None or self.busy:
            return
        self._cancel_pending_margin_update()
        self.crop_rects.pop(self.current_page, None)
        self._draw_crop_overlay()
        self._update_margin_fields()
        self.status_var.set(f"第 {self.current_page + 1} 页已恢复为原页面边界。")

    def choose_output(self) -> None:
        if self.current_file is None or self.busy:
            return
        path = filedialog.asksaveasfilename(
            parent=self.root,
            title="保存裁剪后的 PDF",
            defaultextension=".pdf",
            initialdir=str(self.current_file.parent),
            initialfile=f"{self.current_file.stem}_裁边.pdf",
            filetypes=(("PDF 文件", "*.pdf"),),
        )
        if path:
            self.output_var.set(path)

    def save_pdf(self) -> None:
        if self.current_file is None or self.document is None or self.busy:
            return
        self._flush_pending_margin_update()
        if self.apply_all_var.get():
            apply_all_rect = self.crop_rects.get(self.current_page)
            if apply_all_rect is None:
                messagebox.showwarning(
                    "尚未设置裁剪框",
                    "请先在当前页框选保留区域，再应用到全部页面。",
                    parent=self.root,
                )
                return
        else:
            apply_all_rect = None
            if not self.crop_rects:
                messagebox.showwarning(
                    "尚未设置裁剪框",
                    "请先在至少一页上框选要保留的区域。",
                    parent=self.root,
                )
                return

        destination = Path(self.output_var.get()).expanduser().resolve()
        if destination.suffix.lower() != ".pdf":
            destination = destination.with_suffix(".pdf")
            self.output_var.set(str(destination))
        if destination == self.current_file:
            messagebox.showwarning(
                "不能覆盖原文件",
                "请使用新的输出文件名，原 PDF 会始终保留。",
                parent=self.root,
            )
            return
        if destination.exists() and not messagebox.askyesno(
            "确认覆盖",
            f"输出 PDF 已存在，是否覆盖？\n\n{destination}",
            parent=self.root,
        ):
            return

        crops = dict(self.crop_rects)
        source = self.current_file
        password = self.password
        self.set_busy(True, "正在保存裁剪后的 PDF，请稍候……")

        def worker() -> None:
            try:
                result = crop_pdf(
                    source,
                    destination,
                    crops,
                    apply_all_rect=apply_all_rect,
                    password=password,
                )
            except Exception as exc:
                self.export_queue.put((False, str(exc)))
            else:
                self.export_queue.put((True, result))

        threading.Thread(target=worker, daemon=True).start()
        self.root.after(100, self._poll_export_result)

    def _poll_export_result(self) -> None:
        try:
            success, payload = self.export_queue.get_nowait()
        except queue.Empty:
            self.root.after(100, self._poll_export_result)
            return
        self.set_busy(False)
        if success:
            result = Path(payload)
            self.status_var.set(f"已保存：{result}")
            messagebox.showinfo(
                "裁剪完成",
                f"已生成新的 PDF：\n\n{result}",
                parent=self.root,
            )
        else:
            self.status_var.set("保存失败。")
            messagebox.showerror("保存失败", str(payload), parent=self.root)

    def set_busy(self, value: bool, status: str | None = None) -> None:
        self.busy = value
        if status:
            self.status_var.set(status)
        self.root.configure(cursor="wait" if value else "")
        state = "disabled" if value else "normal"
        self.open_button.configure(state=state)
        self.output_button.configure(state=state if self.document is not None else "disabled")
        self.save_button.configure(state=state if self.document is not None else "disabled")
        self.apply_values_button.configure(
            state=state if self.document is not None else "disabled"
        )
        self.reset_button.configure(state=state if self.document is not None else "disabled")
        self.apply_all_check.configure(state=state)
        for margin_input in self.margin_inputs:
            margin_input.configure(state=state if self.document is not None else "disabled")
        for button in self.margin_step_buttons:
            button.configure(state=state if self.document is not None else "disabled")
        if self.document is not None:
            self.page_combo.configure(state="disabled" if value else "readonly")
            self.previous_button.configure(
                state="normal" if not value and self.current_page > 0 else "disabled"
            )
            self.next_button.configure(
                state=(
                    "normal"
                    if not value and self.current_page + 1 < self.document.page_count
                    else "disabled"
                )
            )
        self.canvas.configure(cursor="wait" if value else "crosshair")

    def close(self, force: bool = False) -> None:
        if self.busy and not force:
            messagebox.showinfo("正在保存", "请等待 PDF 保存完成后再关闭。", parent=self.root)
            return
        self._cancel_pending_margin_update()
        if self.document is not None:
            try:
                self.document.close()
            except Exception:
                pass
            self.document = None
        self.root.destroy()


def build_argument_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="PDF 手动裁边工具")
    parser.add_argument("file", nargs="?", help="启动时自动载入的 PDF 文件")
    parser.add_argument("--smoke-test", action="store_true", help="只检查界面能否初始化")
    parser.add_argument("--auto-close-ms", type=int, default=0, help=argparse.SUPPRESS)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_argument_parser().parse_args(argv)
    require_dependencies()
    enable_windows_dpi_awareness()
    safe_drop_available = False
    if TkinterDnD is not None:
        try:
            root = TkinterDnD.Tk()
            safe_drop_available = True
        except Exception:
            root = tk.Tk()
    else:
        root = tk.Tk()

    gui = PdfCropGui(root, safe_drop_available=safe_drop_available)
    if args.file:
        root.after(100, lambda: gui.load_pdf(args.file))

    if args.smoke_test:
        root.update_idletasks()
        print("PDF_CROP_GUI_SMOKE_TEST=OK")
        print(f"SAFE_DROP_ENABLED={safe_drop_available}")
        gui.close(force=True)
        return 0

    if args.auto_close_ms > 0:
        root.after(args.auto_close_ms, lambda: gui.close(force=True))

    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
