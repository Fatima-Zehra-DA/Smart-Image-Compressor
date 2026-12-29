"""Smart Image Compressor - batch desktop image compressor (Tkinter + Pillow only)."""
import io
import os
import queue
import sys
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, ttk

from PIL import Image, ImageOps, ImageTk, UnidentifiedImageError

APP_NAME = "Smart Image Compressor"
SUPPORTED_FORMATS = {"JPEG", "PNG", "WEBP", "BMP"}
FILE_TYPES = [("Supported images", "*.jpg *.jpeg *.png *.webp *.bmp"), ("All files", "*.*")]
PRESETS = {"Light": ("Better quality", 85), "Medium": ("Balanced", 65), "High": ("Smaller file", 40)}
C = {
    "bg": "#061326", "panel": "#0B1D35", "panel2": "#102744", "border": "#1B3A5B",
    "text": "#F3F7FC", "muted": "#9CB1C9", "blue": "#168BEE", "blue_hover": "#0875D1",
    "green": "#13C88A", "green_hover": "#0EAA74", "yellow": "#F5B942", "red": "#F16D7A",
    "preview": "#07172B", "white": "#FFFFFF",
}


def app_folder():
    """Return the folder beside the script, or beside the packaged EXE."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent

def resource_path(relative_path):
    base_path = getattr(
        sys,
        "_MEIPASS",
        Path(__file__).resolve().parent
    )
    return Path(base_path) / relative_path


def human_size(byte_count):
    if byte_count < 1024 * 1024:
        return f"{byte_count / 1024:.1f} KB"
    return f"{byte_count / (1024 * 1024):.2f} MB"


FORMAT_DETAILS = {
    "JPEG": ("JPEG", ".jpg", "JPEG image", "jpg"),
    "PNG": ("PNG", ".png", "PNG image", "png"),
    "WEBP": ("WEBP", ".webp", "WEBP image", "webp"),
    "BMP": ("BMP", ".bmp", "BMP image", "bmp"),
}


def unique_output_path(folder, source_name, image_format):
    """Create a non-conflicting output name using the original image format."""
    _label, extension, _filetype, _pattern = FORMAT_DETAILS[image_format]
    stem = Path(source_name).stem
    candidate = folder / f"{stem}_compressed{extension}"
    number = 2
    while candidate.exists():
        candidate = folder / f"{stem}_compressed_{number}{extension}"
        number += 1
    return candidate


def inspect_image(path):
    """Validate one still image and return its basic information."""
    path = Path(path)
    if not path.is_file():
        raise FileNotFoundError(f"File not found: {path}")
    with Image.open(path) as source:
        if getattr(source, "is_animated", False) or getattr(source, "n_frames", 1) > 1:
            raise ValueError("Animated images are not supported. Choose a still image.")
        if source.format not in SUPPORTED_FORMATS:
            raise ValueError("Supported formats are JPG, JPEG, PNG, WEBP and BMP.")
        corrected = ImageOps.exif_transpose(source)
        corrected.load()
        dimensions = corrected.size
        image_format = source.format
    return {"path": path, "size": path.stat().st_size, "dimensions": dimensions, "format": image_format}


def _png_color_limit(quality):
    """Map the app's quality presets to meaningfully different PNG palettes.

    PNG has no JPEG-style quality parameter. The palette size controls the
    lossy colour-reduction stage: more colours retain more detail; fewer
    colours generally produce a smaller file. The previous limits (224/160/96)
    were too close for some images, so all three presets produced almost the
    same file size. These wider steps make the presets distinguishable.
    """
    anchors = [(10, 16), (40, 64), (65, 128), (85, 256), (95, 256)]
    value = max(10, min(95, int(quality)))
    for (q1, c1), (q2, c2) in zip(anchors, anchors[1:]):
        if q1 <= value <= q2:
            fraction = (value - q1) / (q2 - q1)
            return max(16, min(256, round(c1 + fraction * (c2 - c1))))
    return 256


def _encode_png(image, max_colours=None):
    """Encode PNG losslessly, or with a reduced colour palette when requested."""
    has_alpha = "A" in image.getbands() or (image.mode == "P" and "transparency" in image.info)

    if max_colours is None:
        # Best-quality lossless PNG optimization. This does not discard colours.
        prepared = image.convert("RGBA" if has_alpha else "RGB")
        try:
            output = io.BytesIO()
            prepared.save(output, format="PNG", optimize=True, compress_level=9)
            return output.getvalue()
        finally:
            prepared.close()

    # Palette quantization is a lossy PNG optimization. RGBA is quantized with
    # FASTOCTREE so transparent pixels remain represented in the PNG palette.
    prepared = image.convert("RGBA" if has_alpha else "RGB")
    try:
        quantized = prepared.quantize(
            colors=max(16, min(256, int(max_colours))),
            method=Image.Quantize.FASTOCTREE,
            dither=Image.Dither.FLOYDSTEINBERG,
        )
        try:
            output = io.BytesIO()
            quantized.save(output, format="PNG", optimize=True, compress_level=9)
            return output.getvalue()
        finally:
            quantized.close()
    finally:
        prepared.close()


def _encode_image(image, image_format, quality):
    """Encode one image in its existing format and return the bytes."""
    has_alpha = "A" in image.getbands() or (image.mode == "P" and "transparency" in image.info)
    output = io.BytesIO()

    if image_format == "JPEG":
        # JPEG has no transparency, so transparent pixels are placed on white.
        if has_alpha:
            rgba = image.convert("RGBA")
            prepared = Image.new("RGB", rgba.size, "white")
            prepared.paste(rgba, mask=rgba.getchannel("A"))
            rgba.close()
        else:
            prepared = image.convert("RGB")
        try:
            prepared.save(output, format="JPEG", quality=int(quality), optimize=True, progressive=True)
        finally:
            prepared.close()
    elif image_format == "PNG":
        # PNG's quality setting is implemented as a palette-colour limit.
        return _encode_png(image, _png_color_limit(quality))
    elif image_format == "WEBP":
        prepared = image.convert("RGBA" if has_alpha else "RGB")
        try:
            prepared.save(output, format="WEBP", quality=int(quality), method=6)
        finally:
            prepared.close()
    else:  # BMP
        prepared = image.convert("RGB")
        try:
            prepared.save(output, format="BMP")
        finally:
            prepared.close()

    return output.getvalue()


def compress_image(path, quality, resize, target_size_kb=None):
    """Create a smaller result when possible; never return a larger file.

    JPEG/WEBP can try a few lower quality values if the requested setting
    creates a larger file. PNG/BMP use format-appropriate lossless encoding.
    If no smaller result is possible, the original file bytes are retained.
    """
    path = Path(path)
    original_bytes = path.read_bytes()
    original_size = len(original_bytes)

    with Image.open(io.BytesIO(original_bytes)) as source:
        if getattr(source, "is_animated", False) or getattr(source, "n_frames", 1) > 1:
            raise ValueError("Animated images are not supported. Choose a still image.")
        image_format = source.format
        if image_format not in SUPPORTED_FORMATS:
            raise ValueError("Unsupported image format.")
        image = ImageOps.exif_transpose(source)
        image.load()

    try:
        if resize:
            image.thumbnail((1920, 1920), Image.Resampling.LANCZOS)
        processed_dimensions = image.size

        if image_format in ("JPEG", "WEBP"):
            # Keep the user's selected quality as the starting point. If that
            # result is too large, make small quality adjustments, but do not
            # go more than 20 points below the selected setting.
            lowest_quality = max(20, int(quality) - 20)
            quality_steps = list(range(int(quality), lowest_quality - 1, -5))
            if quality_steps[-1] != lowest_quality:
                quality_steps.append(lowest_quality)
            data = None
            used_quality = int(quality)
            for candidate_quality in quality_steps:
                candidate = _encode_image(image, image_format, candidate_quality)
                if len(candidate) < original_size:
                    data = candidate
                    used_quality = candidate_quality
                    break
            if data is None:
                # No safe size reduction at this setting; preserve source bytes.
                data = original_bytes
                processed_dimensions = image.size
                retained_original = True
            else:
                retained_original = False
        elif image_format == "PNG":
            # Optional target-size mode: search progressively smaller palettes
            # until the PNG reaches the requested size, or use the smallest
            # candidate if the target cannot be reached without resizing.
            if target_size_kb is not None and target_size_kb > 0:
                target_bytes = int(target_size_kb * 1024)
                palette_steps = [256, 192, 160, 128, 96, 80, 64, 48, 32, 24, 16, 12, 8, 4, 2]
                candidates = []
                data = None
                for colours in palette_steps:
                    candidate = _encode_png(image, colours)
                    candidates.append(candidate)
                    if len(candidate) <= target_bytes:
                        data = candidate
                        break
                if data is None:
                    data = min(candidates, key=len)
                retained_original = len(data) >= original_size
                if retained_original:
                    data = original_bytes
                used_quality = int(quality)
            else:
                # Option A, correctly applied: calculate both a lossless result and
                # a lossy result at the user's selected colour limit, then keep the
                # smaller one. The previous implementation stopped as soon as the
                # lossless result was smaller than the source, which meant the
                # Light/Medium/High setting was ignored for many PNG files.
                lossless_data = _encode_png(image, None)
                target_colours = _png_color_limit(quality)
                selected_lossy_data = _encode_png(image, target_colours)

                # Compare both approaches. This preserves lossless output whenever
                # it is smaller, but allows the selected preset to reduce the file
                # further when palette compression is more effective.
                best_data = min((lossless_data, selected_lossy_data), key=len)

                # If neither method beats the original file, try progressively
                # smaller palettes. Stop at the first result that is smaller than
                # the original; retain the best candidate found so far.
                if len(best_data) >= original_size:
                    fallback_colours = list(range(target_colours - 32, 15, -32))
                    if not fallback_colours or fallback_colours[-1] != 16:
                        fallback_colours.append(16)
                    for colours in fallback_colours:
                        candidate = _encode_png(image, colours)
                        if len(candidate) < len(best_data):
                            best_data = candidate
                        if len(best_data) < original_size:
                            break

                if len(best_data) < original_size:
                    data = best_data
                    retained_original = False
                else:
                    # Never claim a size reduction when the result is larger.
                    data = original_bytes
                    retained_original = True
                    with Image.open(io.BytesIO(original_bytes)) as original_image:
                        processed_dimensions = ImageOps.exif_transpose(original_image).size

                used_quality = int(quality)
        else:  # BMP: BMP has no quality-based compression setting.
            candidate = _encode_image(image, image_format, quality)
            if len(candidate) < original_size:
                data = candidate
                retained_original = False
            else:
                data = original_bytes
                retained_original = True
                with Image.open(io.BytesIO(original_bytes)) as original_image:
                    processed_dimensions = ImageOps.exif_transpose(original_image).size
            used_quality = None
    finally:
        image.close()

    compressed_size = len(data)
    reduction = ((original_size - compressed_size) / original_size * 100) if original_size else 0.0
    return {
        "data": data,
        "original": original_size,
        "compressed": compressed_size,
        "reduction": reduction,
        "dimensions": processed_dimensions,
        "format": image_format,
        "retained_original": retained_original,
        "used_quality": used_quality,
    }


class SmartImageCompressor:
    def __init__(self, root):
        self.root = root
        self.root.title(APP_NAME)
        self.root.geometry("1440x900")
        self.root.minsize(1050, 700)
        self.root.configure(bg=C["bg"])
        self.root.protocol("WM_DELETE_WINDOW", self.close_window)

        self.items = []
        self.selected_index = None
        self.worker_running = False
        self.worker_queue = queue.Queue()
        self.output_folder = app_folder() / "Output"
        self.original_photo = None
        self.compressed_photo = None
        self.closing = False
        self.quality_mode = tk.StringVar(value="Medium")
        self.resize_enabled = tk.BooleanVar(value=False)
        self.target_size_var = tk.StringVar(value="")

        self._setup_styles()
        self._build_ui()
        self.root.after(100, self._poll_worker)
        self._update_action_states()

    # ---------- UI helpers ----------
    def _setup_styles(self):
        style = ttk.Style()
        style.theme_use("clam")
        style.configure("Dark.Treeview", background=C["preview"], fieldbackground=C["preview"],
                        foreground=C["text"], rowheight=29, borderwidth=0, font=("Segoe UI", 9))
        style.configure("Dark.Treeview.Heading", background=C["panel2"], foreground=C["muted"],
                        relief="flat", font=("Segoe UI", 8, "bold"))
        style.map("Dark.Treeview", background=[("selected", "#174B78")], foreground=[("selected", C["white"])])
        style.configure("Dark.Horizontal.TScale", background=C["panel"], troughcolor="#254463")
        style.configure("Dark.Horizontal.TProgressbar", troughcolor="#193653", background=C["blue"], bordercolor=C["panel"])
        style.configure("Dark.Vertical.TScrollbar", background=C["panel2"], troughcolor=C["bg"], arrowcolor=C["muted"], bordercolor=C["bg"])

    def _card(self, parent, padx=14, pady=12):
        return tk.Frame(parent, bg=C["panel"], highlightthickness=1, highlightbackground=C["border"], bd=0, padx=padx, pady=pady)

    def _label(self, parent, text, size=10, color=None, bold=False, **kwargs):
        return tk.Label(parent, text=text, bg=kwargs.pop("bg", C["panel"]), fg=color or C["text"],
                        font=("Segoe UI", size, "bold" if bold else "normal"), **kwargs)

    def _button(self, parent, text, command, color=None, hover=None, **kwargs):
        color, hover = color or C["blue"], hover or C["blue_hover"]
        fg = kwargs.pop("fg", C["white"])
        btn = tk.Button(parent, text=text, command=command, bg=color, fg=fg, activebackground=hover,
                        activeforeground=fg, disabledforeground="#71859D", relief="flat", bd=0,
                        font=kwargs.pop("font", ("Segoe UI", 9, "bold")), padx=kwargs.pop("padx", 12),
                        pady=kwargs.pop("pady", 9), cursor="hand2", **kwargs)
        btn.bind("<Enter>", lambda _e: btn.configure(bg=hover) if str(btn["state"]) == "normal" else None)
        btn.bind("<Leave>", lambda _e: btn.configure(bg=color) if str(btn["state"]) == "normal" else None)
        return btn

    def _build_ui(self):
        header = tk.Frame(self.root, bg=C["bg"])
        header.pack(fill="x", padx=22, pady=(13, 11))
        tk.Label(header, text="▣", bg=C["bg"], fg=C["green"], font=("Segoe UI Symbol", 28, "bold")).pack(side="left", padx=(0, 11))
        title = tk.Frame(header, bg=C["bg"])
        title.pack(side="left")
        tk.Label(title, text=APP_NAME, bg=C["bg"], fg=C["text"], font=("Segoe UI", 20, "bold")).pack(anchor="w")
        tk.Label(title, text="Batch compress images locally. Keep control of quality, size and output.",
                 bg=C["bg"], fg=C["muted"], font=("Segoe UI", 9)).pack(anchor="w")
        tk.Label(header, text="LOCAL  •  PRIVATE  •  BATCH PROCESSING", bg=C["bg"], fg=C["green"],
                 font=("Segoe UI", 9, "bold")).pack(side="right", padx=7)

        host = tk.Frame(self.root, bg=C["bg"])
        host.pack(fill="both", expand=True, padx=20, pady=(0, 12))
        self.body_canvas = tk.Canvas(host, bg=C["bg"], highlightthickness=0, bd=0)
        scrollbar = ttk.Scrollbar(host, orient="vertical", command=self.body_canvas.yview, style="Dark.Vertical.TScrollbar")
        self.body_canvas.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        self.body_canvas.pack(side="left", fill="both", expand=True)
        body = tk.Frame(self.body_canvas, bg=C["bg"])
        self.body_window = self.body_canvas.create_window((0, 0), window=body, anchor="nw")
        body.bind("<Configure>", lambda _e: self.body_canvas.configure(scrollregion=self.body_canvas.bbox("all")))
        self.body_canvas.bind("<Configure>", lambda e: self.body_canvas.itemconfigure(self.body_window, width=e.width))
        self.body_canvas.bind_all("<MouseWheel>", self._on_mousewheel)

        body.grid_columnconfigure(0, weight=7, uniform="main")
        body.grid_columnconfigure(1, weight=4, uniform="main")
        left = tk.Frame(body, bg=C["bg"])
        right = tk.Frame(body, bg=C["bg"])
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 9))
        right.grid(row=0, column=1, sticky="nsew", padx=(9, 0))

        # Upload area and multi-image queue.
        upload = self._card(left, 14, 12)
        upload.pack(fill="x", pady=(0, 10))
        upload_head = tk.Frame(upload, bg=C["panel"])
        upload_head.pack(fill="x")
        self._label(upload_head, "IMAGE WORKSPACE", 10, C["muted"], True).pack(side="left")
        self._label(upload_head, "JPG  /  PNG  /  WEBP  /  BMP", 8, C["muted"]).pack(side="right")
        self.drop_zone = tk.Frame(upload, bg="#0A2745", highlightthickness=1, highlightbackground="#2876B6", cursor="hand2")
        self.drop_zone.pack(fill="x", pady=(10, 0))
        tk.Label(self.drop_zone, text="⇧", bg="#0A2745", fg=C["green"], font=("Segoe UI", 26, "bold")).pack(pady=(5, 0))
        tk.Label(self.drop_zone, text="Click to upload images", bg="#0A2745", fg=C["text"],
                 font=("Segoe UI", 10, "bold")).pack(pady=(0, 2))
        tk.Label(self.drop_zone, text="Select one or more images  •  Still images only", bg="#0A2745", fg=C["muted"],
                 font=("Segoe UI", 8)).pack(pady=(0, 8))
        # Bind the whole upload area, including its child labels, to the file picker.
        upload_click = lambda _e: self.select_images()
        self.drop_zone.bind("<Button-1>", upload_click)
        for child in self.drop_zone.winfo_children():
            child.bind("<Button-1>", upload_click)
        self.queue_card = self._card(left, 11, 10)
        self.queue_card.pack(fill="x", pady=(0, 10))
        queue_head = tk.Frame(self.queue_card, bg=C["panel"])
        queue_head.pack(fill="x", pady=(0, 7))
        self._label(queue_head, "IMAGE QUEUE", 10, C["muted"], True).pack(side="left")
        self.queue_count = self._label(queue_head, "0 images", 8, C["green"], True)
        self.queue_count.pack(side="right")
        columns = ("size", "status", "reduction")
        self.queue_tree = ttk.Treeview(self.queue_card, columns=columns, show="tree headings", height=5, style="Dark.Treeview", selectmode="browse")
        self.queue_tree.heading("#0", text="FILE NAME", anchor="w")
        self.queue_tree.heading("size", text="ORIGINAL", anchor="w")
        self.queue_tree.heading("status", text="STATUS", anchor="w")
        self.queue_tree.heading("reduction", text="SAVED", anchor="e")
        self.queue_tree.column("#0", width=210, minwidth=130)
        self.queue_tree.column("size", width=90, minwidth=70)
        self.queue_tree.column("status", width=85, minwidth=70)
        self.queue_tree.column("reduction", width=75, minwidth=60, anchor="e")
        self.queue_tree.pack(fill="x")
        queue_actions = tk.Frame(self.queue_card, bg=C["panel"])
        queue_actions.pack(fill="x", pady=(8, 0))
        self.add_btn = self._button(queue_actions, "+ Add images", self.select_images, C["panel2"], "#1B3A5B", fg=C["text"], pady=7)
        self.add_btn.pack(side="left")
        self.remove_btn = self._button(queue_actions, "Remove selected", self.remove_selected, C["panel2"], "#1B3A5B", fg=C["text"], pady=7)
        self.remove_btn.pack(side="left", padx=(7, 0))
        self.clear_btn = self._button(queue_actions, "Clear queue", self.clear_queue, C["panel2"], "#1B3A5B", fg=C["text"], pady=7)
        self.clear_btn.pack(side="right")
        self.queue_tree.bind("<<TreeviewSelect>>", self.on_queue_select)

        # Before/after preview and three metrics.
        compare = self._card(left, 12, 10)
        compare.pack(fill="both", expand=True)
        compare_head = tk.Frame(compare, bg=C["panel"])
        compare_head.pack(fill="x", pady=(0, 7))
        self._label(compare_head, "IMAGE COMPARISON", 10, C["muted"], True).pack(side="left")
        self._label(compare_head, "BEFORE  /  AFTER", 8, C["green"], True).pack(side="right")
        previews = tk.Frame(compare, bg=C["panel"])
        previews.pack(fill="both", expand=True)
        previews.grid_columnconfigure(0, weight=1, uniform="preview")
        previews.grid_columnconfigure(1, weight=1, uniform="preview")
        self.original_canvas = self._preview_panel(previews, "BEFORE · ORIGINAL", 0)
        self.compressed_canvas = self._preview_panel(previews, "AFTER · COMPRESSED", 1)
        self.original_canvas.bind("<Configure>", lambda _e: self._refresh_previews())
        self.compressed_canvas.bind("<Configure>", lambda _e: self._refresh_previews())
        self._placeholder(self.original_canvas, "Select an image to preview")
        self._placeholder(self.compressed_canvas, "Compress an image to see the result")
        metrics = self._card(left, 9, 8)
        metrics.pack(fill="x", pady=(9, 0))
        for col in range(3):
            metrics.grid_columnconfigure(col, weight=1, uniform="metric")
        self.original_metric = self._metric(metrics, "ORIGINAL SIZE", "—", 0)
        self.compressed_metric = self._metric(metrics, "COMPRESSED SIZE", "—", 1)
        self.reduction_metric = self._metric(metrics, "REDUCTION", "—", 2, C["green"])

        # Settings and batch actions.
        settings = self._card(right)
        settings.pack(fill="x", pady=(0, 10))
        self._label(settings, "COMPRESSION SETTINGS", 11, C["text"], True).pack(anchor="w")
        self._label(settings, "Choose a preset or fine-tune quality where supported.", 9, C["muted"]).pack(anchor="w", pady=(4, 9))
        self.preset_radios = []
        for name, (desc, value) in PRESETS.items():
            row = tk.Frame(settings, bg=C["panel2"], highlightthickness=1, highlightbackground=C["border"], padx=8, pady=6)
            row.pack(fill="x", pady=3)
            radio = tk.Radiobutton(row, text=f"{name}  ·  {desc}", variable=self.quality_mode, value=name,
                                   command=self._update_quality_ui, bg=C["panel2"], fg=C["text"], selectcolor=C["panel2"],
                                   activebackground=C["panel2"], activeforeground=C["text"], font=("Segoe UI", 9, "bold"), bd=0, highlightthickness=0)
            radio.pack(side="left")
            tk.Label(row, text=str(value), bg=C["panel2"], fg=C["green"], font=("Segoe UI", 10, "bold")).pack(side="right")
            self.preset_radios.append(radio)
        slider_head = tk.Frame(settings, bg=C["panel"])
        slider_head.pack(fill="x", pady=(9, 2))
        self.custom_radio = tk.Radiobutton(slider_head, text="Custom quality", variable=self.quality_mode, value="Custom",
                                           command=self._update_quality_ui, bg=C["panel"], fg=C["text"], selectcolor=C["panel"],
                                           activebackground=C["panel"], activeforeground=C["text"], font=("Segoe UI", 9, "bold"), bd=0, highlightthickness=0)
        self.custom_radio.pack(side="left")
        self.quality_value = tk.Label(slider_head, text="65", bg=C["panel"], fg=C["green"], font=("Segoe UI", 12, "bold"))
        self.quality_value.pack(side="right")
        self.quality_scale = ttk.Scale(settings, from_=10, to=95, orient="horizontal", style="Dark.Horizontal.TScale", command=self._on_quality_change)
        self.quality_scale.set(65)
        self.quality_scale.pack(fill="x", pady=(3, 7))
        self._label(settings, "Quality affects JPEG and WEBP. PNG uses lossless compression; BMP does not use this quality setting. Actual size reduction varies.",
                    8, C["muted"], wraplength=380, justify="left").pack(anchor="w")

        options = self._card(right)
        options.pack(fill="x", pady=(0, 10))
        self._label(options, "OUTPUT OPTIONS", 10, C["muted"], True).pack(anchor="w")
        self.resize_check = tk.Checkbutton(options, text="Resize to fit within 1920 × 1920 px", variable=self.resize_enabled,
                                           bg=C["panel"], fg=C["text"], selectcolor=C["panel2"], activebackground=C["panel"],
                                           activeforeground=C["text"], font=("Segoe UI", 9), bd=0, highlightthickness=0)
        self.resize_check.pack(anchor="w", pady=(7, 4))
        target_row = tk.Frame(options, bg=C["panel"])
        target_row.pack(fill="x", pady=(3, 7))
        self._label(target_row, "PNG target size (KB, optional):", 8, C["muted"]).pack(side="left")
        self.target_size_entry = tk.Entry(target_row, textvariable=self.target_size_var, width=9,
                                          bg=C["preview"], fg=C["text"], insertbackground=C["text"],
                                          relief="flat", highlightthickness=1,
                                          highlightbackground=C["border"], highlightcolor=C["blue"],
                                          font=("Segoe UI", 9))
        self.target_size_entry.pack(side="right", padx=(6, 0), ipady=4)
        self._label(options, "For PNG only: enter a target size (e.g. 100). The app will reduce colours progressively to approach it. Exact targets are not guaranteed. Output keeps the original format. PNG and WEBP transparency is preserved; JPEG transparency becomes white. EXIF metadata is not copied.", 8, C["muted"],
                    wraplength=380, justify="left").pack(anchor="w", pady=(0, 8))
        folder_row = tk.Frame(options, bg=C["panel"])
        folder_row.pack(fill="x")
        self.folder_text = tk.Label(folder_row, text=str(self.output_folder), bg=C["panel"], fg=C["muted"],
                                    font=("Segoe UI", 8), justify="left", anchor="w", wraplength=245)
        self.folder_text.pack(side="left", fill="x", expand=True)
        self.folder_btn = self._button(folder_row, "Change folder", self.choose_output_folder, C["panel2"], "#1B3A5B", fg=C["text"], font=("Segoe UI", 8, "bold"), padx=9, pady=7)
        self.folder_btn.pack(side="right", padx=(7, 0))

        self.compress_all_btn = self._button(right, "✦   Compress all images", self.compress_all, C["green"], C["green_hover"], pady=11)
        self.compress_all_btn.pack(fill="x", pady=(0, 7))
        self.compress_selected_btn = self._button(right, "Compress selected image", self.compress_selected, C["blue"], C["blue_hover"], pady=9)
        self.compress_selected_btn.pack(fill="x", pady=(0, 7))
        status_row = tk.Frame(right, bg=C["bg"])
        status_row.pack(fill="x", pady=(0, 6))
        self.status_label = tk.Label(status_row, text="Add images to begin.", bg=C["bg"], fg=C["muted"], font=("Segoe UI", 8), anchor="w", wraplength=270)
        self.status_label.pack(side="left", fill="x", expand=True)
        self.progress = ttk.Progressbar(status_row, mode="indeterminate", length=85, style="Dark.Horizontal.TProgressbar")
        self.progress.pack(side="right")
        self.progress.pack_forget()
        self.save_selected_btn = self._button(right, "↓   Save selected image", self.save_selected, C["blue"], C["blue_hover"], pady=9)
        self.save_selected_btn.pack(fill="x", pady=(3, 7))
        self.save_all_btn = self._button(right, "↓   Save all to output folder", self.save_all, C["panel2"], "#1B3A5B", fg=C["text"], pady=9)
        self.save_all_btn.pack(fill="x")
        self.save_selected_btn.configure(state="disabled")
        self.save_all_btn.configure(state="disabled")

    def _metric(self, parent, title, value, column, accent=None):
        cell = tk.Frame(parent, bg=C["panel"])
        cell.grid(row=0, column=column, sticky="nsew", padx=5)
        if column:
            tk.Frame(parent, bg=C["border"], width=1).grid(row=0, column=column, sticky="nsw", pady=3)
        tk.Label(cell, text=title, bg=C["panel"], fg=C["muted"], font=("Segoe UI", 8, "bold")).pack(pady=(0, 4))
        value_label = tk.Label(cell, text=value, bg=C["panel"], fg=accent or C["text"], font=("Segoe UI", 12, "bold"))
        value_label.pack()
        return value_label

    def _preview_panel(self, parent, title, column):
        panel = tk.Frame(parent, bg=C["preview"], highlightthickness=1, highlightbackground=C["border"])
        panel.grid(row=0, column=column, sticky="nsew", padx=(0, 5) if column == 0 else (5, 0))
        tk.Label(panel, text=title, bg=C["preview"], fg=C["muted"], font=("Segoe UI", 8, "bold")).pack(anchor="w", padx=8, pady=(6, 1))
        canvas = tk.Canvas(panel, bg=C["preview"], height=175, highlightthickness=0, bd=0)
        canvas.pack(fill="both", expand=True, padx=6, pady=(0, 6))
        return canvas

    def _placeholder(self, canvas, message):
        canvas.delete("all")
        canvas.create_text(max(canvas.winfo_width() // 2, 100), max(canvas.winfo_height() // 2, 60),
                           text="▧\n" + message, fill=C["muted"], font=("Segoe UI", 9), justify="center")

    def _on_mousewheel(self, event):
        if self.body_canvas.winfo_exists():
            self.body_canvas.yview_scroll(int(-event.delta / 120), "units")

    # ---------- Image queue ----------
    def select_images(self):
        if self.worker_running:
            return
        paths = filedialog.askopenfilenames(title="Choose one or more images", filetypes=FILE_TYPES)
        if paths:
            self.add_images(paths)

    def add_images(self, paths):
        if self.worker_running:
            return
        added, errors = 0, []
        known = {str(item["path"]).casefold() for item in self.items}
        for raw_path in paths:
            try:
                info = inspect_image(raw_path)
                key = str(info["path"]).casefold()
                if key in known:
                    continue
                known.add(key)
                item = {**info, "data": None, "compressed": 0, "reduction": None, "status": "Waiting"}
                self.items.append(item)
                added += 1
            except Exception as exc:
                errors.append(f"{Path(raw_path).name}: {exc}")
        self._refresh_queue()
        if self.items and self.selected_index is None:
            self._select_index(0)
        if errors:
            summary = "\n\n".join(errors[:6])
            if len(errors) > 6:
                summary += f"\n\n…and {len(errors) - 6} more file(s)."
            self._message("Some files could not be added", summary, "warning")
        elif added:
            self.status_label.configure(text=f"Added {added} image(s) to the queue.")
        elif not added:
            self.status_label.configure(text="Those images are already in the queue.")
        self._update_action_states()

    def _refresh_queue(self):
        self.queue_tree.delete(*self.queue_tree.get_children())
        for index, item in enumerate(self.items):
            reduction = f"{item['reduction']:.1f}%" if item["reduction"] is not None and item["reduction"] >= 0 else (f"{abs(item['reduction']):.1f}% larger" if item["reduction"] is not None else "—")
            self.queue_tree.insert("", "end", iid=str(index), text=item["path"].name,
                                   values=(human_size(item["size"]), item["status"], reduction))
        if self.selected_index is not None and 0 <= self.selected_index < len(self.items):
            self.queue_tree.selection_set(str(self.selected_index))
            self.queue_tree.focus(str(self.selected_index))
        self.queue_count.configure(text=f"{len(self.items)} image(s)")
        self._update_action_states()

    def _select_index(self, index):
        if not (0 <= index < len(self.items)):
            return
        self.selected_index = index
        iid = str(index)
        self.queue_tree.selection_set(iid)
        self.queue_tree.focus(iid)
        self.queue_tree.see(iid)
        self._show_selected_item()

    def on_queue_select(self, _event=None):
        selection = self.queue_tree.selection()
        if selection:
            self.selected_index = int(selection[0])
            self._show_selected_item()
            self._update_action_states()

    def _show_selected_item(self):
        if self.selected_index is None or self.selected_index >= len(self.items):
            return
        item = self.items[self.selected_index]
        try:
            with Image.open(item["path"]) as source:
                original = ImageOps.exif_transpose(source)
                original.load()
                self._show_image(original, self.original_canvas, "original")
                original.close()
        except Exception:
            self._placeholder(self.original_canvas, "Original preview unavailable")
        if item["data"]:
            try:
                with Image.open(io.BytesIO(item["data"])) as image:
                    image.load()
                    self._show_image(image, self.compressed_canvas, "compressed")
            except Exception:
                self._placeholder(self.compressed_canvas, "Compressed preview unavailable")
        else:
            self._placeholder(self.compressed_canvas, "Compress this image to see the result")
        self.original_metric.configure(text=f"{human_size(item['size'])}  ·  {item['format']}")
        self.compressed_metric.configure(text=f"{human_size(item['compressed'])}  ·  {item.get('output_format', item['format'])}" if item["data"] else "—")
        if item["reduction"] is None:
            self.reduction_metric.configure(text="—", fg=C["green"])
        elif item["reduction"] >= 0:
            self.reduction_metric.configure(text=f"{item['reduction']:.1f}%", fg=C["green"])
        else:
            self.reduction_metric.configure(text=f"{abs(item['reduction']):.1f}% larger", fg=C["yellow"])
        if item.get("retained_original"):
            self.status_label.configure(text=f"{item['path'].name}  •  No smaller result; original retained.")
        else:
            quality_note = f"  •  Quality used: {item['used_quality']}" if item.get("used_quality") is not None else ""
            self.status_label.configure(text=f"{item['path'].name}  •  {item['dimensions'][0]} × {item['dimensions'][1]} px{quality_note}")

    def _show_image(self, image, canvas, which):
        canvas.update_idletasks()
        max_w = max(canvas.winfo_width() - 16, 120)
        max_h = max(canvas.winfo_height() - 16, 90)
        preview = image.copy()
        preview.thumbnail((max_w, max_h), Image.Resampling.LANCZOS)
        photo = ImageTk.PhotoImage(preview)
        preview.close()
        canvas.delete("all")
        canvas.create_image(canvas.winfo_width() // 2, canvas.winfo_height() // 2, image=photo, anchor="center")
        if which == "original":
            self.original_photo = photo
        else:
            self.compressed_photo = photo

    def _refresh_previews(self):
        if self.selected_index is not None and self.selected_index < len(self.items):
            self._show_selected_item()

    def remove_selected(self):
        if self.worker_running:
            return
        selection = self.queue_tree.selection()
        if not selection:
            return
        index = int(selection[0])
        del self.items[index]
        self.selected_index = None
        self._refresh_queue()
        if self.items:
            self._select_index(min(index, len(self.items) - 1))
        else:
            self._placeholder(self.original_canvas, "Select an image to preview")
            self._placeholder(self.compressed_canvas, "Compress an image to see the result")
            self.original_metric.configure(text="—")
            self.compressed_metric.configure(text="—")
            self.reduction_metric.configure(text="—")
            self.status_label.configure(text="Queue is empty.")

    def clear_queue(self):
        if self.worker_running:
            return
        self.items.clear()
        self.selected_index = None
        self._refresh_queue()
        self._placeholder(self.original_canvas, "Select an image to preview")
        self._placeholder(self.compressed_canvas, "Compress an image to see the result")
        self.original_metric.configure(text="—")
        self.compressed_metric.configure(text="—")
        self.reduction_metric.configure(text="—")
        self.status_label.configure(text="Queue cleared.")

    # ---------- Quality and output folder ----------
    def _update_quality_ui(self):
        mode = self.quality_mode.get()
        if mode == "Custom":
            self.quality_scale.configure(state="normal")
        else:
            value = PRESETS[mode][1]
            self.quality_scale.set(value)
            self.quality_scale.configure(state="disabled")
        self.quality_value.configure(text=str(round(float(self.quality_scale.get()))))

    def _on_quality_change(self, value):
        self.quality_value.configure(text=str(int(float(value) + 0.5)))
        if self.quality_mode.get() != "Custom":
            self.quality_mode.set("Custom")
            self.quality_scale.configure(state="normal")

    def _get_quality(self):
        return PRESETS[self.quality_mode.get()][1] if self.quality_mode.get() in PRESETS else int(float(self.quality_scale.get()) + 0.5)

    def choose_output_folder(self):
        selected = filedialog.askdirectory(title="Choose output folder", initialdir=str(self.output_folder))
        if selected:
            self.output_folder = Path(selected)
            self.folder_text.configure(text=str(self.output_folder))

    # ---------- Compression workers: no Tkinter calls from worker threads ----------
    def compress_all(self):
        indices = [i for i, item in enumerate(self.items) if item["status"] != "Compressing"]
        if indices:
            self._start_worker(indices)

    def compress_selected(self):
        if self.selected_index is None:
            self._message("Select an image", "Choose an image in the queue first.", "warning")
            return
        self._start_worker([self.selected_index])

    def _start_worker(self, indices):
        if self.worker_running:
            return
        if not indices:
            self._message("Nothing to compress", "Add at least one valid image to the queue.", "warning")
            return
        quality, resize = self._get_quality(), self.resize_enabled.get()
        target_text = self.target_size_var.get().strip()
        try:
            target_size_kb = float(target_text) if target_text else None
            if target_size_kb is not None and target_size_kb <= 0:
                raise ValueError
        except ValueError:
            self._message("Invalid target size", "Enter a positive number of KB, or leave the field blank.", "warning")
            return
        self.worker_running = True
        self._set_controls(False)
        self.progress.pack(side="right")
        self.progress.start(12)
        for index in indices:
            self.items[index]["status"] = "Compressing"
        self._refresh_queue()
        self.status_label.configure(text=f"Compressing {len(indices)} image(s)…")
        threading.Thread(target=self._compression_worker, args=(indices, quality, resize, target_size_kb), daemon=True).start()

    def _compression_worker(self, indices, quality, resize, target_size_kb=None):
        for index in indices:
            item = self.items[index]
            try:
                result = compress_image(item["path"], quality, resize, target_size_kb)
                self.worker_queue.put(("item", index, result))
            except Exception as exc:
                self.worker_queue.put(("item_error", index, str(exc)))
        self.worker_queue.put(("done", len(indices), None))

    def _poll_worker(self):
        try:
            while True:
                kind, index, payload = self.worker_queue.get_nowait()
                if kind == "item":
                    item = self.items[index]
                    item.update({"data": payload["data"], "compressed": payload["compressed"],
                                 "reduction": payload["reduction"], "output_dimensions": payload["dimensions"],
                                 "output_format": payload["format"],
                                 "retained_original": payload["retained_original"],
                                 "used_quality": payload["used_quality"],
                                 "status": "Original retained" if payload["retained_original"] else "Compressed"})
                elif kind == "item_error":
                    self.items[index]["status"] = "Failed"
                    self.items[index]["error"] = payload
                elif kind == "done":
                    self.worker_running = False
                    self.progress.stop()
                    self.progress.pack_forget()
                    self._set_controls(True)
                    completed = sum(1 for item in self.items if item["data"] is not None)
                    retained = sum(1 for item in self.items if item.get("retained_original"))
                    failed = sum(1 for item in self.items if item["status"] == "Failed")
                    self.status_label.configure(text=f"Finished: {completed} ready, {retained} original(s) retained, {failed} failed.")
                    self._update_action_states()
                self._refresh_queue()
                if self.selected_index == index and kind in ("item", "item_error"):
                    self._show_selected_item()
        except queue.Empty:
            pass
        if self.root.winfo_exists():
            self.root.after(100, self._poll_worker)

    def _set_controls(self, enabled):
        state = "normal" if enabled else "disabled"
        for widget in (self.add_btn, self.remove_btn, self.clear_btn, self.folder_btn,
                       self.compress_all_btn, self.compress_selected_btn, self.resize_check, self.custom_radio):
            widget.configure(state=state)
        for widget in self.preset_radios:
            widget.configure(state=state)
        self.quality_scale.configure(state=("normal" if enabled and self.quality_mode.get() == "Custom" else "disabled"))
        if enabled:
            self._update_action_states()

    def _update_action_states(self):
        if not hasattr(self, "save_selected_btn"):
            return
        selected_ready = self.selected_index is not None and self.selected_index < len(self.items) and self.items[self.selected_index]["data"] is not None
        any_ready = any(item["data"] is not None for item in self.items)
        running = self.worker_running
        self.save_selected_btn.configure(state="normal" if selected_ready and not running else "disabled")
        self.save_all_btn.configure(state="normal" if any_ready and not running else "disabled")
        self.compress_all_btn.configure(state="normal" if self.items and not running else "disabled")
        self.compress_selected_btn.configure(state="normal" if selected_ready is False and self.selected_index is not None and not running else ("normal" if selected_ready and not running else "disabled"))
        self.add_btn.configure(state="disabled" if running else "normal")
        self.remove_btn.configure(state="disabled" if running or self.selected_index is None else "normal")
        self.clear_btn.configure(state="disabled" if running or not self.items else "normal")

    # ---------- Explicit saving: compression itself never saves files ----------
    def save_selected(self):
        if self.selected_index is None:
            return
        item = self.items[self.selected_index]
        if not item["data"]:
            self._message("Not compressed yet", "Compress this image before saving it.", "warning")
            return
        image_format = item.get("output_format", item["format"])
        _format_name, extension, filetype_label, pattern = FORMAT_DETAILS[image_format]
        suggested = f"{item['path'].stem}_compressed{extension}"
        destination = filedialog.asksaveasfilename(title="Save compressed image", initialdir=str(self.output_folder),
                                                   initialfile=suggested, defaultextension=extension,
                                                   filetypes=[(filetype_label, f"*.{pattern}")])
        if destination:
            try:
                Path(destination).write_bytes(item["data"])
                self.status_label.configure(text=f"Saved {Path(destination).name}")
            except OSError as exc:
                self._message("Could not save image", str(exc), "error")

    def save_all(self):
        ready = [item for item in self.items if item["data"] is not None]
        if not ready:
            return
        try:
            self.output_folder.mkdir(parents=True, exist_ok=True)
            saved = []
            for item in ready:
                destination = unique_output_path(self.output_folder, item["path"].name,
                                                 item.get("output_format", item["format"]))
                destination.write_bytes(item["data"])
                saved.append(destination.name)
            self.status_label.configure(text=f"Saved {len(saved)} compressed image(s) to {self.output_folder}")
            self._message("Batch saved successfully", f"Saved {len(saved)} image(s) to:\n\n{self.output_folder}", "success")
        except OSError as exc:
            self._message("Could not save images", f"Check that the output folder is writable.\n\n{exc}", "error")

    # ---------- Dialogs and window lifecycle ----------
    def _message(self, title, message, kind="info"):
        palette = {"info": (C["panel2"], C["blue"], "i"), "success": ("#103A36", C["green"], "✓"),
                   "warning": ("#3B3020", C["yellow"], "!"), "error": ("#3C2632", C["red"], "×")}
        bg, accent, symbol = palette.get(kind, palette["info"])
        win = tk.Toplevel(self.root)
        win.title(title)
        win.configure(bg=C["bg"])
        win.resizable(False, False)
        win.transient(self.root)
        win.grab_set()
        box = tk.Frame(win, bg=bg, padx=20, pady=17, highlightthickness=1, highlightbackground=accent)
        box.pack(fill="both", expand=True, padx=2, pady=2)
        tk.Label(box, text=symbol, bg=bg, fg=accent, font=("Segoe UI", 21, "bold")).pack(anchor="w")
        tk.Label(box, text=title, bg=bg, fg=C["text"], font=("Segoe UI", 12, "bold")).pack(anchor="w", pady=(4, 7))
        tk.Label(box, text=message, bg=bg, fg=C["muted"], font=("Segoe UI", 9), justify="left", wraplength=420).pack(anchor="w")
        self._button(box, "Got it", win.destroy, accent, accent).pack(anchor="e", pady=(14, 0))
        win.update_idletasks()
        x = self.root.winfo_rootx() + (self.root.winfo_width() - win.winfo_width()) // 2
        y = self.root.winfo_rooty() + (self.root.winfo_height() - win.winfo_height()) // 2
        win.geometry(f"+{max(0, x)}+{max(0, y)}")
        win.bind("<Return>", lambda _e: win.destroy())
        win.bind("<Escape>", lambda _e: win.destroy())

    def close_window(self):
        if self.worker_running:
            self._message("Please wait", "Image compression is still running. Wait for it to finish before closing the application.", "warning")
            return
        try:
            self.body_canvas.unbind_all("<MouseWheel>")
        except Exception:
            pass
        self.root.destroy()


def main():
    root = tk.Tk()

    try:
        root.iconbitmap(default=str(resource_path("app.ico")))
    except tk.TclError:
        pass

    SmartImageCompressor(root)
    root.mainloop()


if __name__ == "__main__":
    main()
