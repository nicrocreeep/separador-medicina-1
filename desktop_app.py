from __future__ import annotations

import base64
import hashlib
import json
import os
import queue
import shutil
import threading
import uuid
import zipfile
from datetime import datetime
from pathlib import Path, PurePosixPath
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from modules import engine, manual_review

DESKTOP_VERSION = "1.0.1"
APP_TITLE = "Organizador Medicina — Desktop"
MAX_ZIP_BYTES = 2 * 1024 * 1024 * 1024
MAX_ZIP_RATIO = 250


def _json_encode(value):
    if isinstance(value, Path):
        return {"__om_type__": "path", "value": str(value)}
    if isinstance(value, set):
        return {"__om_type__": "set", "value": [_json_encode(v) for v in sorted(value, key=str)]}
    if isinstance(value, tuple):
        return {"__om_type__": "tuple", "value": [_json_encode(v) for v in value]}
    if isinstance(value, dict):
        return {str(k): _json_encode(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_json_encode(v) for v in value]
    return value


def _json_decode(value):
    if isinstance(value, list):
        return [_json_decode(v) for v in value]
    if isinstance(value, dict):
        kind = value.get("__om_type__")
        if kind == "path":
            return Path(value["value"])
        if kind == "set":
            return set(_json_decode(v) for v in value.get("value", []))
        if kind == "tuple":
            return tuple(_json_decode(v) for v in value.get("value", []))
        return {k: _json_decode(v) for k, v in value.items()}
    return value


def _atomic_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + f".{uuid.uuid4().hex}.tmp")
    with temp.open("w", encoding="utf-8") as handle:
        json.dump(_json_encode(payload), handle, ensure_ascii=False, indent=2)
        handle.flush()
        os.fsync(handle.fileno())
    try:
        os.chmod(temp, 0o600)
    except OSError:
        pass
    os.replace(temp, path)


def _read_json(path: Path) -> dict | None:
    try:
        with path.open("r", encoding="utf-8") as handle:
            payload = json.load(handle)
        decoded = _json_decode(payload)
        return decoded if isinstance(decoded, dict) else None
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        return None


def _unique_destination(folder: Path, filename: str) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    safe = Path(filename).name.replace("/", "_").replace("\\", "_").strip(" .")
    if not safe:
        safe = "documento.pdf"
    candidate = folder / safe
    if not candidate.exists():
        return candidate
    stem, suffix = candidate.stem, candidate.suffix
    counter = 2
    while True:
        candidate = folder / f"{stem}_{counter}{suffix}"
        if not candidate.exists():
            return candidate
        counter += 1


def _copy_inputs_to_entry(selected_files: tuple[str, ...], entry_dir: Path) -> list[Path]:
    """Copia PDFs ou extrai PDFs de ZIPs com validação de caminho e limites."""
    entry_dir.mkdir(parents=True, exist_ok=True)
    copied: list[Path] = []
    for raw in selected_files:
        source = Path(raw)
        suffix = source.suffix.lower()
        if suffix == ".pdf":
            destination = _unique_destination(entry_dir, source.name)
            shutil.copy2(source, destination)
            copied.append(destination)
            continue
        if suffix != ".zip":
            continue
        total_uncompressed = 0
        with zipfile.ZipFile(source) as archive:
            members = []
            for info in archive.infolist():
                if info.is_dir():
                    continue
                member = PurePosixPath(info.filename.replace("\\", "/"))
                if member.is_absolute() or ".." in member.parts:
                    continue
                mode = (info.external_attr >> 16) & 0xFFFF
                if (mode & 0o170000) == 0o120000:
                    continue
                if member.suffix.lower() != ".pdf":
                    continue
                total_uncompressed += int(info.file_size)
                if total_uncompressed > MAX_ZIP_BYTES:
                    raise ValueError("O ZIP excede 2 GB descompactados.")
                ratio = info.file_size / max(1, info.compress_size)
                if ratio > MAX_ZIP_RATIO and info.file_size > 10 * 1024 * 1024:
                    raise ValueError(f"Taxa de compressão suspeita no ZIP: {member.name}")
                members.append((info, member.name))
            if len(members) > 4000:
                raise ValueError("O ZIP contém mais de 4.000 PDFs.")
            for info, name in members:
                destination = _unique_destination(entry_dir, name)
                with archive.open(info, "r") as src, destination.open("xb") as dst:
                    shutil.copyfileobj(src, dst, length=1024 * 1024)
                copied.append(destination)
    return copied


class OrganizadorDesktop:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title(f"{APP_TITLE} {DESKTOP_VERSION}")
        self.root.geometry("1420x900")
        self.root.minsize(1120, 720)

        self.events: queue.Queue = queue.Queue()
        self.busy = False
        self.base_config: dict = {}
        self.active_batch: Path | None = None
        self.batch_manifest: dict = {}
        self.analysis: dict | None = None
        self.analysis_mode = "normal"
        self.selected_item_index: int | None = None
        self.preview_paths: list[Path] = []
        self.preview_path_index = 0
        self.preview_page = 0
        self.preview_photo = None
        self.preview_fit_mode = "page"
        self.preview_zoom = 1.0
        self.preview_total_pages = 0
        self.preview_canvas_window = None
        self.preview_resize_after = None
        self._last_preview_size = None
        self.tree_items: dict[str, int] = {}
        self.target_items: list[int] = []
        self.report_path: Path | None = None
        self._benner_source: Path | None = None
        self._selected_docs: tuple[str, ...] = ()

        self._setup_style()
        if not self._load_or_create_config():
            self.root.destroy()
            return
        self._build_ui()
        self._scan_batches()
        self._restore_latest_batch()
        self.root.after(100, self._poll_events)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

    def _setup_style(self):
        style = ttk.Style()
        for theme in ("vista", "clam"):
            try:
                style.theme_use(theme)
                break
            except tk.TclError:
                continue
        style.configure("Header.TLabel", font=("Segoe UI", 19, "bold"))
        style.configure("Subheader.TLabel", font=("Segoe UI", 11, "bold"))
        style.configure("Primary.TButton", font=("Segoe UI", 10, "bold"), padding=7)
        style.configure("Treeview", rowheight=27, font=("Segoe UI", 9))
        style.configure("Treeview.Heading", font=("Segoe UI", 9, "bold"))

    def _load_or_create_config(self) -> bool:
        config = engine.load_config()
        if config is None:
            messagebox.showinfo(
                "Primeira configuração",
                "Escolha a pasta oficial onde ficam os dossiês dos colaboradores.\n"
                "O aplicativo criará nela as pastas de Entrada e Controle.",
            )
            selected = filedialog.askdirectory(title="Selecione a pasta oficial dos dossiês")
            if not selected:
                return False
            config = engine.default_config_for_dossier(Path(selected))
            for key in ("dossier_dir", "entry_dir", "app_root"):
                Path(config[key]).mkdir(parents=True, exist_ok=True)
            engine.write_config(config)
        else:
            for key in ("dossier_dir", "entry_dir", "app_root"):
                Path(config[key]).mkdir(parents=True, exist_ok=True)

        self.base_config = dict(config)
        self._activate_engine_paths(Path(config["entry_dir"]))
        try:
            engine.migrate_legacy_database(engine.DB_PATH)
        except Exception as exc:
            messagebox.showwarning("Migração do cadastro", f"Não foi possível migrar o banco antigo:\n{exc}")
        engine.init_db()
        (Path(config["app_root"]) / "LOTES").mkdir(parents=True, exist_ok=True)
        return True

    def _activate_engine_paths(self, entry_dir: Path):
        config = dict(self.base_config)
        config["entry_dir"] = str(entry_dir.resolve())
        engine.apply_config(config)
        for folder in (
            engine.DOSSIER_DIR, engine.ENTRY_DIR, engine.APP_ROOT,
            engine.DATA_DIR, engine.REPORT_DIR, engine.PENDING_DIR,
        ):
            Path(folder).mkdir(parents=True, exist_ok=True)
        engine.init_db()

    @property
    def app_root(self) -> Path:
        return Path(self.base_config["app_root"])

    @property
    def batches_root(self) -> Path:
        return self.app_root / "LOTES"

    def _build_ui(self):
        header = ttk.Frame(self.root, padding=(16, 12))
        header.pack(fill="x")
        ttk.Label(header, text="Organizador Medicina", style="Header.TLabel").pack(anchor="w")
        ttk.Label(
            header,
            text="Aplicativo local • OCR, prontuários, ASOs e Central de Conferência",
        ).pack(anchor="w", pady=(2, 0))
        ttk.Label(
            header,
            text=f"Motor {engine.ENGINE_VERSION}  |  Dados locais: {self.app_root}",
            foreground="#52616b",
        ).pack(anchor="w", pady=(5, 0))

        self.notebook = ttk.Notebook(self.root)
        self.notebook.pack(fill="both", expand=True, padx=12, pady=(0, 12))
        self.tab_batch = ttk.Frame(self.notebook, padding=12)
        self.tab_central = ttk.Frame(self.notebook, padding=10)
        self.tab_report = ttk.Frame(self.notebook, padding=10)
        self.notebook.add(self.tab_batch, text="  Lotes e processamento  ")
        self.notebook.add(self.tab_central, text="  Central de Pendências  ")
        self.notebook.add(self.tab_report, text="  Relatório e saída  ")
        self._build_batch_tab()
        self._build_central_tab()
        self._build_report_tab()
        self._set_busy(False)

    def _build_batch_tab(self):
        top = ttk.LabelFrame(self.tab_batch, text="Novo processamento", padding=12)
        top.pack(fill="x")
        self.benner_label = ttk.Label(top, text="Planilha Benner: nenhuma selecionada")
        self.benner_label.grid(row=0, column=0, sticky="w")
        ttk.Button(top, text="Selecionar planilha Benner (.xlsx)", command=self._choose_benner).grid(
            row=0, column=1, padx=8, sticky="e"
        )
        self.docs_label = ttk.Label(top, text="Documentos: nenhum selecionado")
        self.docs_label.grid(row=1, column=0, sticky="w", pady=(10, 0))
        ttk.Button(top, text="Selecionar PDFs ou ZIP", command=self._choose_documents).grid(
            row=1, column=1, padx=8, pady=(10, 0), sticky="e"
        )
        self.start_button = ttk.Button(
            top, text="CRIAR LOTE E ANALISAR", style="Primary.TButton",
            command=self._create_and_analyze,
        )
        self.start_button.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(15, 0))
        top.columnconfigure(0, weight=1)

        resume = ttk.LabelFrame(self.tab_batch, text="Retomar lote interrompido", padding=12)
        resume.pack(fill="x", pady=(12, 0))
        self.batch_combo = ttk.Combobox(resume, state="readonly")
        self.batch_combo.pack(side="left", fill="x", expand=True)
        ttk.Button(resume, text="Atualizar lista", command=self._scan_batches).pack(side="left", padx=6)
        self.resume_button = ttk.Button(resume, text="RETOMAR LOTE", command=self._resume_selected)
        self.resume_button.pack(side="left")

        comp = ttk.LabelFrame(self.tab_batch, text="Complementar prontuários já pendentes com novos ASOs", padding=12)
        comp.pack(fill="x", pady=(12, 0))
        ttk.Label(
            comp,
            text=(
                "Selecione apenas os novos ASOs. O motor consulta os PDFs em PENDENTES_CONFERENCIA "
                "e reutiliza o índice salvo, sem reler o conteúdo já indexado."
            ),
            wraplength=1000,
        ).pack(anchor="w")
        self.complement_button = ttk.Button(
            comp, text="SELECIONAR NOVOS ASOs E COMPLEMENTAR",
            command=self._start_complement,
        )
        self.complement_button.pack(anchor="w", pady=(8, 0))

        status = ttk.LabelFrame(self.tab_batch, text="Andamento", padding=12)
        status.pack(fill="both", expand=True, pady=(12, 0))
        self.status_var = tk.StringVar(value="Pronto para iniciar.")
        ttk.Label(status, textvariable=self.status_var, wraplength=1100).pack(anchor="w")
        self.progress = ttk.Progressbar(status, mode="determinate", maximum=100)
        self.progress.pack(fill="x", pady=(10, 8))
        self.summary_var = tk.StringVar(value="Nenhum lote carregado.")
        ttk.Label(status, textvariable=self.summary_var, style="Subheader.TLabel").pack(anchor="w")
        ttk.Label(
            status,
            text=(
                "O OCR e os checkpoints ficam no disco local. Fechar o aplicativo não apaga os lotes; "
                "abra novamente e use RETOMAR LOTE para continuar."
            ),
            wraplength=1100,
            foreground="#52616b",
        ).pack(anchor="w", pady=(12, 0))

    def _build_central_tab(self):
        info = ttk.Frame(self.tab_central)
        info.pack(fill="x")
        self.central_summary = tk.StringVar(value="Nenhum lote analisado.")
        ttk.Label(info, textvariable=self.central_summary, style="Subheader.TLabel").pack(anchor="w")
        ttk.Label(
            info,
            text="Selecione uma pendência à esquerda. As ações ficam visíveis acima do PDF; use os controles para ajustar e percorrer o documento.",
            foreground="#52616b",
        ).pack(anchor="w", pady=(3, 8))

        split = ttk.Panedwindow(self.tab_central, orient="horizontal")
        split.pack(fill="both", expand=True)
        left = ttk.Frame(split, padding=(0, 0, 8, 0))
        right = ttk.Frame(split, padding=(8, 0, 0, 0))
        split.add(left, weight=1)
        split.add(right, weight=3)

        self.pending_tree = ttk.Treeview(
            left, columns=("kind", "employee", "reason"), show="tree headings", selectmode="browse"
        )
        self.pending_tree.heading("#0", text="Documento / pacote")
        self.pending_tree.heading("kind", text="Tipo")
        self.pending_tree.heading("employee", text="Colaborador")
        self.pending_tree.heading("reason", text="Motivo")
        self.pending_tree.column("#0", width=230, stretch=True)
        self.pending_tree.column("kind", width=110, stretch=False)
        self.pending_tree.column("employee", width=140, stretch=True)
        self.pending_tree.column("reason", width=240, stretch=True)
        self.pending_tree.grid(row=0, column=0, sticky="nsew")
        yscroll = ttk.Scrollbar(left, orient="vertical", command=self.pending_tree.yview)
        yscroll.grid(row=0, column=1, sticky="ns")
        xscroll = ttk.Scrollbar(left, orient="horizontal", command=self.pending_tree.xview)
        xscroll.grid(row=1, column=0, sticky="ew")
        self.pending_tree.configure(yscrollcommand=yscroll.set, xscrollcommand=xscroll.set)
        left.rowconfigure(0, weight=1)
        left.columnconfigure(0, weight=1)
        self.pending_tree.bind("<<TreeviewSelect>>", self._on_pending_selected)

        detail = ttk.LabelFrame(right, text="Conferência do documento", padding=10)
        detail.pack(fill="both", expand=True)
        self.item_title = tk.StringVar(value="Nenhum documento selecionado")
        ttk.Label(detail, textvariable=self.item_title, style="Subheader.TLabel", wraplength=850).pack(anchor="w")
        self.item_meta = tk.StringVar(value="")
        ttk.Label(detail, textvariable=self.item_meta, wraplength=850, justify="left").pack(anchor="w", pady=(4, 8))

        # Ações ficam antes da área expansível do PDF para nunca desaparecerem abaixo da tela.
        controls = ttk.LabelFrame(detail, text="Ações disponíveis", padding=8)
        controls.pack(fill="x", pady=(0, 8))
        target_row = ttk.Frame(controls)
        target_row.pack(fill="x")
        ttk.Label(target_row, text="Prontuário de destino:").pack(side="left")
        self.target_combo = ttk.Combobox(target_row, state="readonly")
        self.target_combo.pack(side="left", fill="x", expand=True, padx=8)
        self.attach_button = ttk.Button(target_row, text="JUNTAR AO PRONTUÁRIO", command=self._attach_selected)
        self.attach_button.pack(side="left")

        action_row = ttk.Frame(controls)
        action_row.pack(fill="x", pady=(8, 0))
        self.manual_aso_button = ttk.Button(
            action_row, text="Montar pacote a partir deste ASO", command=self._open_manual_package
        )
        self.manual_aso_button.pack(side="left")
        self.approve_date_button = ttk.Button(
            action_row, text="Aprovar associação por data", command=self._approve_date_candidate
        )
        self.approve_date_button.pack(side="left", padx=6)
        self.confirm_package_button = ttk.Button(
            action_row, text="Confirmar pacote revisado", command=self._confirm_blocked_package
        )
        self.confirm_package_button.pack(side="left", padx=6)
        self.exclude_package_button = ttk.Button(
            action_row, text="Excluir pacote", command=self._exclude_blocked_package
        )
        self.exclude_package_button.pack(side="right", padx=(6, 0))
        self.exclude_button = ttk.Button(
            action_row, text="EXCLUIR EXAME DO LOTE", command=self._exclude_selected
        )
        self.exclude_button.pack(side="right")

        pdf_toolbar = ttk.Frame(detail)
        pdf_toolbar.pack(fill="x")
        file_row = ttk.Frame(pdf_toolbar)
        file_row.pack(fill="x")
        self.pdf_file_combo = ttk.Combobox(file_row, state="readonly", width=44)
        self.pdf_file_combo.pack(side="left", fill="x", expand=True)
        self.pdf_file_combo.bind("<<ComboboxSelected>>", self._on_pdf_file_change)
        ttk.Button(file_row, text="◀ Página", command=lambda: self._change_page(-1)).pack(side="left", padx=(6, 2))
        self.pdf_page_var = tk.StringVar(value="Página —")
        ttk.Label(file_row, textvariable=self.pdf_page_var, width=13, anchor="center").pack(side="left", padx=4)
        ttk.Button(file_row, text="Página ▶", command=lambda: self._change_page(1)).pack(side="left", padx=2)
        ttk.Button(file_row, text="Abrir PDF", command=self._open_selected_pdf).pack(side="left", padx=(6, 0))

        view_row = ttk.Frame(pdf_toolbar)
        view_row.pack(fill="x", pady=(5, 0))
        ttk.Label(view_row, text="Visualização:").pack(side="left")
        ttk.Button(view_row, text="Ajustar à página", command=lambda: self._set_preview_fit("page")).pack(side="left", padx=(6, 3))
        ttk.Button(view_row, text="Ajustar à largura", command=lambda: self._set_preview_fit("width")).pack(side="left", padx=3)
        ttk.Button(view_row, text="− Zoom", command=lambda: self._zoom_preview(0.85)).pack(side="left", padx=(12, 3))
        ttk.Button(view_row, text="+ Zoom", command=lambda: self._zoom_preview(1.18)).pack(side="left", padx=3)
        ttk.Label(view_row, text="Dica: Ctrl + roda do mouse altera o zoom.", foreground="#52616b").pack(side="left", padx=8)

        preview_frame = ttk.Frame(detail)
        preview_frame.pack(fill="both", expand=True, pady=(7, 0))
        preview_frame.rowconfigure(0, weight=1)
        preview_frame.columnconfigure(0, weight=1)
        self.pdf_canvas = tk.Canvas(
            preview_frame, background="#3b4650", highlightthickness=0, xscrollincrement=30, yscrollincrement=30
        )
        self.pdf_canvas.grid(row=0, column=0, sticky="nsew")
        canvas_y_scroll = ttk.Scrollbar(preview_frame, orient="vertical", command=self.pdf_canvas.yview)
        canvas_y_scroll.grid(row=0, column=1, sticky="ns")
        canvas_x_scroll = ttk.Scrollbar(preview_frame, orient="horizontal", command=self.pdf_canvas.xview)
        canvas_x_scroll.grid(row=1, column=0, sticky="ew")
        self.pdf_canvas.configure(yscrollcommand=canvas_y_scroll.set, xscrollcommand=canvas_x_scroll.set)
        self.pdf_image_label = ttk.Label(self.pdf_canvas, anchor="center")
        self.preview_canvas_window = self.pdf_canvas.create_window((8, 8), window=self.pdf_image_label, anchor="nw")
        self.pdf_canvas.bind("<MouseWheel>", self._on_preview_mousewheel)
        self.pdf_image_label.bind("<MouseWheel>", self._on_preview_mousewheel)
        self.pdf_canvas.bind("<Configure>", self._on_preview_resize)
        self._set_central_action_state("none")

    def _build_report_tab(self):
        top = ttk.Frame(self.tab_report)
        top.pack(fill="x")
        self.report_summary = tk.StringVar(value="O relatório de movimentação aparecerá aqui.")
        ttk.Label(top, textvariable=self.report_summary, style="Subheader.TLabel").pack(anchor="w")
        buttons = ttk.Frame(top)
        buttons.pack(anchor="w", pady=8)
        self.finalize_button = ttk.Button(
            buttons, text="CONFIRMAR E MOVIMENTAR DOSSIÊS", style="Primary.TButton",
            command=self._confirm_and_move,
        )
        self.finalize_button.pack(side="left")
        ttk.Button(
            buttons, text="Separar ASOs encontrados dentro de prontuários",
            command=self._choose_aso_extractions,
        ).pack(side="left", padx=6)
        ttk.Button(buttons, text="Abrir pasta de dossiês", command=lambda: self._open_path(Path(engine.DOSSIER_DIR))).pack(side="left", padx=6)
        ttk.Button(buttons, text="Abrir pasta de pendências", command=lambda: self._open_path(Path(engine.PENDING_DIR))).pack(side="left")
        ttk.Button(buttons, text="Abrir relatório CSV", command=self._open_report).pack(side="left", padx=6)
        self.output_tree = ttk.Treeview(
            self.tab_report, columns=("type", "employee", "date", "result", "destination"),
            show="headings",
        )
        for col, label, width in (
            ("type", "Tipo", 150), ("employee", "Colaborador", 190),
            ("date", "Data", 100), ("result", "Resultado", 420), ("destination", "Destino", 480),
        ):
            self.output_tree.heading(col, text=label)
            self.output_tree.column(col, width=width, stretch=True)
        scroll = ttk.Scrollbar(self.tab_report, orient="vertical", command=self.output_tree.yview)
        self.output_tree.configure(yscrollcommand=scroll.set)
        self.output_tree.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")

    def _choose_benner(self):
        selected = filedialog.askopenfilename(
            title="Selecione a exportação do Benner",
            filetypes=[("Planilha Excel", "*.xlsx")],
        )
        if selected:
            self._benner_source = Path(selected)
            self.benner_label.configure(text=f"Planilha Benner: {self._benner_source.name}")

    def _choose_documents(self):
        selected = filedialog.askopenfilenames(
            title="Selecione PDFs e/ou ZIPs com PDFs",
            filetypes=[("PDF ou ZIP", "*.pdf *.zip"), ("PDF", "*.pdf"), ("ZIP", "*.zip")],
        )
        if selected:
            self._selected_docs = tuple(selected)
            self.docs_label.configure(text=f"Documentos selecionados: {len(selected)} arquivo(s)")

    def _write_manifest(self):
        if self.active_batch is not None:
            _atomic_json(self.active_batch / "lote.json", self.batch_manifest)

    def _create_and_analyze(self):
        if self.busy:
            return
        if not self._benner_source or not self._benner_source.is_file():
            messagebox.showerror("Planilha Benner", "Selecione a planilha XLSX exportada do Benner.")
            return
        if not self._selected_docs:
            messagebox.showerror("Documentos", "Selecione PDFs ou um ZIP com PDFs.")
            return
        batch_id = datetime.now().strftime("%Y%m%d_%H%M%S") + "_" + uuid.uuid4().hex[:8]
        batch_root = self.batches_root / batch_id
        entry_dir = batch_root / "ENTRADAS"
        checkpoint_dir = batch_root / "OCR_CHECKPOINTS"
        try:
            entry_dir.mkdir(parents=True, exist_ok=False)
            checkpoint_dir.mkdir(parents=True, exist_ok=True)
            benner_copy = batch_root / "benner_atual.xlsx"
            shutil.copy2(self._benner_source, benner_copy)
            latest_benner = self.app_root / "benner_ultimo_importado.xlsx"
            shutil.copy2(benner_copy, latest_benner)
            copied = _copy_inputs_to_entry(self._selected_docs, entry_dir)
            if not copied:
                raise ValueError("Nenhum PDF válido foi encontrado nos arquivos selecionados.")
            self.active_batch = batch_root
            self.analysis = None
            self.analysis_mode = "normal"
            self.batch_manifest = {
                "batch_id": batch_id,
                "mode": "normal",
                "status": "uploaded",
                "created_at": datetime.now().isoformat(timespec="seconds"),
                "benner_file": str(benner_copy.resolve()),
                "entry_dir": str(entry_dir.resolve()),
                "checkpoint_dir": str(checkpoint_dir.resolve()),
                "staged_files": [str(p.resolve()) for p in copied],
                "input_count": len(copied),
            }
            self._write_manifest()
            self._scan_batches()
            self._activate_batch_paths()
            self._run_analysis()
        except Exception as exc:
            messagebox.showerror("Não foi possível criar o lote", str(exc))

    def _activate_batch_paths(self):
        if self.active_batch is None:
            raise RuntimeError("Nenhum lote selecionado.")
        self._activate_engine_paths(Path(self.batch_manifest["entry_dir"]))

    def _run_analysis(self):
        if self.busy or self.active_batch is None:
            return
        self._activate_batch_paths()
        self.batch_manifest["status"] = "processing"
        self._write_manifest()
        batch_root = self.active_batch
        manifest = dict(self.batch_manifest)
        self._set_busy(True)
        self.status_var.set("Análise iniciada. Os checkpoints serão gravados após cada PDF.")
        self.progress["value"] = 0

        def work():
            try:
                self._activate_engine_paths(Path(manifest["entry_dir"]))
                benner_path = Path(manifest["benner_file"])
                if not benner_path.is_file():
                    raise FileNotFoundError("A planilha Benner salva neste lote não foi encontrada.")
                stats = engine.import_benner_xlsx(benner_path)
                self.events.put(("status", f"Cadastro Benner carregado: {stats.get('people', 0)} colaboradores."))

                def progress(fraction, message):
                    self.events.put(("progress", float(fraction), str(message)))

                if manifest.get("mode") == "complement":
                    selected_asos = [Path(p) for p in manifest.get("staged_files", [])]
                    result = engine.analyze_pending_complement(
                        selected_asos,
                        progress_callback=progress,
                        checkpoint_dir=Path(manifest["checkpoint_dir"]),
                    )
                else:
                    result = engine.analyze_pdfs(
                        progress_callback=progress,
                        checkpoint_dir=Path(manifest["checkpoint_dir"]),
                    )
                _atomic_json(batch_root / "analise.json", result)
                manifest["status"] = "review"
                manifest["analysis_saved_at"] = datetime.now().isoformat(timespec="seconds")
                manifest["result_summary"] = {
                    "total": int(result.get("total", 0) or 0),
                    "ready": int(result.get("ready", 0) or 0),
                    "review": int(result.get("review", 0) or 0),
                }
                _atomic_json(batch_root / "lote.json", manifest)
                self.events.put(("completed", result, manifest))
            except Exception as exc:
                manifest["status"] = "interrupted"
                manifest["last_error"] = str(exc)
                _atomic_json(batch_root / "lote.json", manifest)
                self.events.put(("failed", str(exc), manifest))

        threading.Thread(target=work, name="OrganizadorOCR", daemon=True).start()

    def _scan_batches(self):
        if not hasattr(self, "batch_combo"):
            return
        rows = []
        self._batch_options = {}
        if self.batches_root.exists():
            for folder in sorted(self.batches_root.iterdir(), reverse=True):
                manifest = _read_json(folder / "lote.json")
                if not manifest or manifest.get("status") == "finished":
                    continue
                label = (
                    f"{folder.name} | {str(manifest.get('mode', 'normal')).upper()} | "
                    f"{str(manifest.get('status', '')).upper()} | "
                    f"{manifest.get('input_count', manifest.get('result_summary', {}).get('total', 0))} PDF(s)"
                )
                rows.append(label)
                self._batch_options[label] = (folder, manifest)
        self.batch_combo["values"] = rows
        if rows and not self.batch_combo.get():
            self.batch_combo.current(0)

    def _restore_latest_batch(self):
        if self.batch_combo["values"]:
            self.batch_combo.current(0)
            self._resume_selected()

    def _resume_selected(self):
        if self.busy:
            return
        selected = self._batch_options.get(self.batch_combo.get())
        if not selected:
            messagebox.showinfo("Retomar lote", "Não há lote disponível para retomar.")
            return
        folder, manifest = selected
        self.active_batch = folder
        self.batch_manifest = manifest
        self.analysis_mode = str(manifest.get("mode", "normal"))
        self._activate_batch_paths()
        analysis_path = folder / "analise.json"
        if analysis_path.is_file():
            loaded = _read_json(analysis_path)
            if loaded is not None:
                self.analysis = loaded
                self._on_analysis_loaded()
                return
        entry_files = list(Path(manifest["entry_dir"]).glob("*.pdf"))
        if not entry_files and self.analysis_mode != "complement":
            messagebox.showerror(
                "Lote sem arquivos",
                "Os PDFs de entrada não estão mais disponíveis. Os checkpoints não substituem os arquivos originais.",
            )
            return
        self._run_analysis()

    def _start_complement(self):
        if self.busy:
            return
        self._activate_engine_paths(Path(self.base_config["entry_dir"]))
        pending = list(Path(engine.PENDING_DIR).glob("*.pdf"))
        if not pending:
            messagebox.showinfo("Complementação", "A pasta PENDENTES_CONFERENCIA ainda não possui PDFs.")
            return
        if not (self.app_root / "benner_ultimo_importado.xlsx").is_file():
            messagebox.showinfo("Complementação", "Importe primeiro uma planilha Benner em um lote normal.")
            return
        selected = filedialog.askopenfilenames(
            title="Selecione apenas os novos ASOs",
            filetypes=[("PDF", "*.pdf")],
        )
        if not selected:
            return
        batch_id = "COMPLEMENTO_" + datetime.now().strftime("%Y%m%d_%H%M%S") + "_" + uuid.uuid4().hex[:6]
        batch_root = self.batches_root / batch_id
        entry_dir = batch_root / "ENTRADAS"
        try:
            entry_dir.mkdir(parents=True, exist_ok=False)
            checkpoint_dir = batch_root / "OCR_CHECKPOINTS"
            checkpoint_dir.mkdir(parents=True, exist_ok=True)
            copied = []
            for raw in selected:
                source = Path(raw)
                if source.suffix.lower() != ".pdf":
                    continue
                target = _unique_destination(entry_dir, source.name)
                shutil.copy2(source, target)
                copied.append(target)
            if not copied:
                raise ValueError("Nenhum ASO em PDF foi selecionado.")
            self.active_batch = batch_root
            self.analysis = None
            self.analysis_mode = "complement"
            self.batch_manifest = {
                "batch_id": batch_id,
                "mode": "complement",
                "status": "uploaded",
                "created_at": datetime.now().isoformat(timespec="seconds"),
                "benner_file": str((self.app_root / "benner_ultimo_importado.xlsx").resolve()),
                "entry_dir": str(entry_dir.resolve()),
                "checkpoint_dir": str(checkpoint_dir.resolve()),
                "staged_files": [str(p.resolve()) for p in copied],
                "input_count": len(copied),
            }
            self._write_manifest()
            self._scan_batches()
            self._activate_batch_paths()
            self._run_analysis()
        except Exception as exc:
            messagebox.showerror("Complementação", str(exc))

    def _on_analysis_loaded(self):
        if self.analysis is None:
            return
        unresolved = manual_review.unresolved_count(self.analysis)
        self.status_var.set("Lote recuperado do armazenamento local.")
        self.summary_var.set(
            f"PDFs analisados: {self.analysis.get('total', 0)}  |  "
            f"Prontos: {self.analysis.get('ready', 0)}  |  "
            f"Pendências: {unresolved}"
        )
        self._refresh_central()
        self._refresh_report()
        self.notebook.select(self.tab_central if unresolved else self.tab_report)

    def _set_busy(self, state: bool):
        self.busy = bool(state)
        for button in (
            self.start_button, self.resume_button, self.complement_button,
            self.finalize_button, self.attach_button,
        ):
            try:
                button.configure(state="disabled" if self.busy else "normal")
            except (AttributeError, tk.TclError):
                pass
        if self.busy:
            self._set_central_action_state("none")

    def _poll_events(self):
        try:
            while True:
                event = self.events.get_nowait()
                kind = event[0]
                if kind == "status":
                    self.status_var.set(event[1])
                elif kind == "progress":
                    percent = max(0.0, min(100.0, event[1] * 100))
                    self.progress["value"] = percent
                    self.status_var.set(event[2])
                elif kind == "completed":
                    self.analysis = event[1]
                    self.batch_manifest = event[2]
                    self._set_busy(False)
                    self._on_analysis_loaded()
                    self._scan_batches()
                    messagebox.showinfo(
                        "Análise concluída",
                        f"Análise concluída.\nProntos: {self.analysis.get('ready', 0)}\n"
                        f"Pendências: {manual_review.unresolved_count(self.analysis)}",
                    )
                elif kind == "failed":
                    self.batch_manifest = event[2]
                    self._set_busy(False)
                    self.status_var.set("O processamento foi interrompido. Os checkpoints concluídos foram preservados.")
                    self._scan_batches()
                    messagebox.showerror("Falha no processamento", event[1])
                elif kind == "movement_done":
                    self._set_busy(False)
                    self._on_movement_finished(event[1])
                elif kind == "movement_failed":
                    self._set_busy(False)
                    messagebox.showerror("Falha na movimentação", event[1])
        except queue.Empty:
            pass
        self.root.after(100, self._poll_events)

    def _save_current_analysis(self):
        if self.active_batch is not None and self.analysis is not None:
            _atomic_json(self.active_batch / "analise.json", self.analysis)
            self.batch_manifest["status"] = "review"
            self.batch_manifest["analysis_saved_at"] = datetime.now().isoformat(timespec="seconds")
            self._write_manifest()

    def _refresh_central(self):
        self.pending_tree.delete(*self.pending_tree.get_children())
        self.tree_items.clear()
        if self.analysis is None:
            self.central_summary.set("Nenhum lote analisado.")
            return
        unresolved = manual_review.unresolved_count(self.analysis)
        self.central_summary.set(
            f"Itens aguardando decisão: {unresolved}  |  "
            f"Prontos: {self.analysis.get('ready', 0)}  |  "
            "A exclusão remove somente a cópia do lote, nunca o arquivo original selecionado."
        )
        for index, item in enumerate(self.analysis.get("items", [])):
            if item.get("ready") or item.get("manual_excluded") or item.get("manual_attached_to") is not None:
                continue
            row = manual_review._row_for_item(self.analysis, item)
            if item.get("manual_is_aso"):
                kind = "ASO parcial"
                reason = row.get("Resultado", "ASO precisa ser conferido")
            elif item.get("is_upseg_group") and item.get("aso_source"):
                kind = "Pacote UPSEG"
                reason = row.get("Resultado", "Pacote bloqueado")
            else:
                kind = "Documento"
                reason = row.get("Resultado", "Documento sem associação")
            title = str(item.get("display_name") or row.get("Arquivo original") or Path(str(item.get("source") or "Documento")).name)
            employee = str(item.get("employee") or row.get("Colaborador") or "não identificado")
            iid = self.pending_tree.insert("", "end", text=title, values=(kind, employee, str(reason)[:180]))
            self.tree_items[iid] = index
        self._set_central_action_state("none")
        self._render_preview(None)

    def _set_central_action_state(self, kind: str):
        widgets = (
            self.target_combo, self.attach_button, self.manual_aso_button,
            self.approve_date_button, self.confirm_package_button,
            self.exclude_button, self.exclude_package_button,
        )
        for widget in widgets:
            try:
                widget.configure(state="disabled")
            except Exception:
                pass
        mapping = {
            "individual": (self.target_combo, self.attach_button, self.exclude_button),
            "aso": (self.manual_aso_button, self.exclude_button),
            "blocked": (self.confirm_package_button, self.exclude_package_button),
        }
        for widget in mapping.get(kind, ()):
            try:
                widget.configure(state="normal" if not self.busy else "disabled")
            except Exception:
                pass

    def _on_pending_selected(self, _event=None):
        selected = self.pending_tree.selection()
        if not selected or self.analysis is None:
            self.selected_item_index = None
            self._set_central_action_state("none")
            self._render_preview(None)
            return
        index = self.tree_items[selected[0]]
        self.selected_item_index = index
        item = self.analysis["items"][index]
        row = manual_review._row_for_item(self.analysis, item)
        kind = "aso" if item.get("manual_is_aso") else (
            "blocked" if item.get("is_upseg_group") and item.get("aso_source") else "individual"
        )
        self.item_title.set(str(item.get("display_name") or row.get("Arquivo original") or "Documento"))
        self.item_meta.set(
            f"Colaborador: {item.get('employee') or row.get('Colaborador') or 'não identificado'}\n"
            f"CPF: {row.get('CPF mascarado', 'não identificado')}\n"
            f"Tipo: {row.get('Tipo identificado', item.get('doc_type', 'não identificado'))}\n"
            f"Atendimento: {item.get('attendance_type') or row.get('Tipo de atendimento', 'não identificado')}\n"
            f"Data: {item.get('date') or row.get('Data no nome', 'não identificada')}\n"
            f"Motivo: {row.get('Resultado', 'não informado')}"
        )
        self.preview_paths = self._paths_for_item(item)
        self.preview_path_index = 0
        self.preview_page = 0
        self._update_pdf_selector()
        self._render_preview(self.preview_paths[0] if self.preview_paths else None)
        self._set_central_action_state(kind)
        self._fill_targets()
        if item.get("date_review_candidates"):
            self.approve_date_button.configure(state="normal" if not self.busy else "disabled")

    def _paths_for_item(self, item: dict) -> list[Path]:
        raw = item.get("source_files") or item.get("exam_sources") or []
        if not raw and item.get("source"):
            raw = [item["source"]]
        paths = []
        for value in raw:
            path = Path(value)
            if path.is_file() and path.suffix.lower() == ".pdf" and path not in paths:
                paths.append(path)
        if item.get("aso_source"):
            aso = Path(item["aso_source"])
            if aso.is_file() and aso not in paths:
                paths.insert(0, aso)
        return paths

    def _update_pdf_selector(self):
        values = [f"{i + 1}. {path.name}" for i, path in enumerate(self.preview_paths)]
        self.pdf_file_combo["values"] = values
        if values:
            self.pdf_file_combo.current(0)
        else:
            self.pdf_file_combo.set("PDF original indisponível")

    def _on_pdf_file_change(self, _event=None):
        current = self.pdf_file_combo.current()
        if 0 <= current < len(self.preview_paths):
            self.preview_path_index = current
            self.preview_page = 0
            self._render_preview(self.preview_paths[current])

    def _render_preview(self, path: Path | None):
        self.preview_photo = None
        self.pdf_image_label.configure(image="", text="")
        self.pdf_canvas.configure(scrollregion=(0, 0, 0, 0))
        self.pdf_page_var.set("Página —")
        self.preview_total_pages = 0
        if path is None:
            self.pdf_image_label.configure(text="Selecione uma pendência para visualizar o PDF.")
            return
        if engine.fitz is None:
            self.pdf_image_label.configure(text="PyMuPDF não está disponível para visualizar o PDF.")
            return
        try:
            with engine.fitz.open(path) as document:
                if document.is_encrypted or len(document) == 0:
                    raise ValueError("PDF protegido ou sem páginas.")
                self.preview_page = max(0, min(self.preview_page, len(document) - 1))
                self.preview_total_pages = len(document)
                page = document[self.preview_page]

                canvas_width = self.pdf_canvas.winfo_width()
                canvas_height = self.pdf_canvas.winfo_height()
                available_width = max(420, canvas_width - 34)
                available_height = max(300, canvas_height - 34)
                if self.preview_fit_mode == "page":
                    scale = min(available_width / max(1, page.rect.width),
                                available_height / max(1, page.rect.height))
                elif self.preview_fit_mode == "width":
                    scale = available_width / max(1, page.rect.width)
                else:
                    scale = self.preview_zoom
                scale = max(0.25, min(float(scale), 3.0))

                pix = page.get_pixmap(matrix=engine.fitz.Matrix(scale, scale), alpha=False)
                encoded = base64.b64encode(pix.tobytes("png")).decode("ascii")
                self.preview_photo = tk.PhotoImage(data=encoded)
                self.pdf_image_label.configure(
                    image=self.preview_photo,
                    text=f"{path.name} — página {self.preview_page + 1} de {len(document)}",
                    compound="top",
                    anchor="center",
                )
                self.pdf_canvas.update_idletasks()
                bounds = self.pdf_canvas.bbox("all")
                if bounds:
                    self.pdf_canvas.configure(
                        scrollregion=(0, 0, max(bounds[2] + 8, canvas_width), max(bounds[3] + 8, canvas_height))
                    )
                else:
                    self.pdf_canvas.configure(scrollregion=(0, 0, pix.width + 24, pix.height + 48))
                self.pdf_canvas.xview_moveto(0)
                self.pdf_canvas.yview_moveto(0)
                self.pdf_page_var.set(f"Página {self.preview_page + 1} de {len(document)}")
        except Exception as exc:
            self.pdf_image_label.configure(text=f"Não foi possível abrir {path.name}:\n{exc}")
            self.pdf_page_var.set("Falha ao abrir PDF")

    def _set_preview_fit(self, mode: str):
        if mode not in {"page", "width"}:
            return
        self.preview_fit_mode = mode
        self._render_preview(
            self.preview_paths[self.preview_path_index] if self.preview_paths else None
        )

    def _zoom_preview(self, factor: float):
        if not self.preview_paths:
            return
        if self.preview_fit_mode != "zoom":
            # O modo de zoom começa em 100%; os modos de ajuste permanecem disponíveis.
            self.preview_zoom = 1.0
        self.preview_fit_mode = "zoom"
        self.preview_zoom = max(0.35, min(3.0, self.preview_zoom * factor))
        self._render_preview(self.preview_paths[self.preview_path_index])

    def _on_preview_mousewheel(self, event):
        if event.state & 0x0004:
            self._zoom_preview(1.10 if event.delta > 0 else 0.90)
        elif event.state & 0x0001:
            self.pdf_canvas.xview_scroll(int(-event.delta / 120 * 3), "units")
        else:
            self.pdf_canvas.yview_scroll(int(-event.delta / 120 * 3), "units")
        return "break"

    def _on_preview_resize(self, event=None):
        if self.preview_fit_mode not in {"page", "width"} or not self.preview_paths:
            return
        size = (self.pdf_canvas.winfo_width(), self.pdf_canvas.winfo_height())
        if size == self._last_preview_size or min(size) < 100:
            return
        self._last_preview_size = size
        if self.preview_resize_after is not None:
            try:
                self.root.after_cancel(self.preview_resize_after)
            except tk.TclError:
                pass
        self.preview_resize_after = self.root.after(
            180,
            lambda: self._render_preview(
                self.preview_paths[self.preview_path_index] if self.preview_paths else None
            ),
        )

    def _change_page(self, delta: int):
        if not self.preview_paths:
            return
        path = self.preview_paths[self.preview_path_index]
        try:
            with engine.fitz.open(path) as document:
                self.preview_page = max(0, min(len(document) - 1, self.preview_page + delta))
        except Exception:
            return
        self._render_preview(path)

    def _open_selected_pdf(self):
        if self.preview_paths:
            self._open_path(self.preview_paths[self.preview_path_index])

    def _open_path(self, path: Path):
        try:
            path = Path(path)
            if not path.exists():
                raise FileNotFoundError(path)
            if os.name == "nt":
                os.startfile(str(path))
            else:
                import subprocess
                subprocess.Popen(["xdg-open", str(path)])
        except Exception as exc:
            messagebox.showerror("Abrir arquivo", str(exc))

    def _fill_targets(self):
        self.target_items = []
        labels = []
        if self.analysis is not None:
            for index, item, row in manual_review._package_targets(self.analysis):
                self.target_items.append(index)
                labels.append(
                    f"{item.get('employee')} | {item.get('attendance_type')} | {item.get('date')}"
                )
        self.target_combo["values"] = labels
        if labels:
            self.target_combo.current(0)
        else:
            self.target_combo.set("Nenhum prontuário elegível encontrado")

    def _attach_selected(self):
        if self.analysis is None or self.selected_item_index is None:
            return
        target_position = self.target_combo.current()
        if target_position < 0 or target_position >= len(self.target_items):
            messagebox.showwarning("Prontuário de destino", "Não há prontuário elegível.")
            return
        try:
            manual_review.attach_pending_pdf(
                self.analysis, self.selected_item_index, self.target_items[target_position],
                engine, confirm_outside_window=False,
            )
        except ValueError as exc:
            if "fora da janela automática" not in str(exc):
                messagebox.showerror("Não foi possível anexar", str(exc))
                return
            if not messagebox.askyesno(
                "Exceção de data",
                f"{exc}\n\nVocê conferiu visualmente o PDF e confirma que ele pertence a este atendimento?",
            ):
                return
            try:
                manual_review.attach_pending_pdf(
                    self.analysis, self.selected_item_index, self.target_items[target_position],
                    engine, confirm_outside_window=True,
                )
            except Exception as retry_exc:
                messagebox.showerror("Não foi possível anexar", str(retry_exc))
                return
        except Exception as exc:
            messagebox.showerror("Não foi possível anexar", str(exc))
            return
        self._save_current_analysis()
        self._refresh_central()
        self._refresh_report()
        messagebox.showinfo("Central de Pendências", "Documento anexado ao prontuário selecionado.")

    def _exclude_selected(self):
        if self.analysis is None or self.selected_item_index is None:
            return
        if not messagebox.askyesno(
            "Excluir do lote",
            "O documento será excluído somente deste lote. O arquivo original escolhido no computador não será apagado.\n\nContinuar?",
        ):
            return
        try:
            manual_review.exclude_document(self.analysis, self.selected_item_index, engine)
            self._save_current_analysis()
            self._refresh_central()
            self._refresh_report()
        except Exception as exc:
            messagebox.showerror("Não foi possível excluir", str(exc))

    def _confirm_blocked_package(self):
        if self.analysis is None or self.selected_item_index is None:
            return
        if not messagebox.askyesno(
            "Confirmar pacote",
            "Confirme que abriu e conferiu os PDFs deste pacote e que todos pertencem à pessoa e ao atendimento exibidos.",
        ):
            return
        try:
            manual_review.confirm_blocked_package(self.analysis, self.selected_item_index, True)
            self._save_current_analysis()
            self._refresh_central()
            self._refresh_report()
            messagebox.showinfo("Pacote confirmado", "O pacote foi liberado após sua conferência manual.")
        except Exception as exc:
            messagebox.showerror("Pacote não liberado", str(exc))

    def _exclude_blocked_package(self):
        if self.analysis is None or self.selected_item_index is None:
            return
        if not messagebox.askyesno(
            "Excluir pacote",
            "Todos os PDFs deste pacote serão excluídos somente deste lote. Os arquivos originais externos não serão apagados.\n\nContinuar?",
        ):
            return
        try:
            manual_review.exclude_package(self.analysis, self.selected_item_index)
            self._save_current_analysis()
            self._refresh_central()
            self._refresh_report()
        except Exception as exc:
            messagebox.showerror("Não foi possível excluir o pacote", str(exc))

    def _approve_date_candidate(self):
        if self.analysis is None or self.selected_item_index is None:
            return
        item = self.analysis["items"][self.selected_item_index]
        candidates = item.get("date_review_candidates", [])
        if not candidates:
            return
        details = []
        for candidate in candidates:
            details.append(
                f"Exame: {candidate.get('exam_label') or ', '.join(candidate.get('exam_keys', []))}\n"
                f"Data do exame: {candidate.get('exam_date')}\n"
                f"Data do ASO: {candidate.get('aso_date')}\n"
                f"Diferença: {candidate.get('delta_days')} dia(s)\n"
                f"Identidade: {candidate.get('identity_basis')}"
            )
        if not messagebox.askyesno(
            "Confirmar associação por data",
            "Confira o PDF aberto e os dados abaixo. A janela automática continua sendo de 3 dias; "
            "esta ação registra uma aprovação manual do caso sinalizado.\n\n" + "\n\n".join(details),
        ):
            return
        try:
            engine.apply_date_review_approvals(self.analysis, {self.selected_item_index: True})
            self._save_current_analysis()
            self._refresh_central()
            self._refresh_report()
        except Exception as exc:
            messagebox.showerror("Não foi possível aprovar", str(exc))

    def _open_manual_package(self):
        if self.analysis is None or self.selected_item_index is None:
            return
        aso_index = self.selected_item_index
        aso_item = self.analysis["items"][aso_index]
        collaborators: list[dict] = []
        attachable = [
            (index, item, path)
            for index, item, path in manual_review._manual_attachable_documents(self.analysis, engine)
            if index != aso_index
        ]
        if not attachable:
            messagebox.showwarning("Montagem manual", "Não há laudos/documentos disponíveis para selecionar.")
            return

        dialog = tk.Toplevel(self.root)
        dialog.title("Montar prontuário manualmente a partir do ASO")
        dialog.geometry("820x700")
        dialog.transient(self.root)
        dialog.grab_set()
        body = ttk.Frame(dialog, padding=12)
        body.pack(fill="both", expand=True)

        ttk.Label(body, text="1. Confirmar funcionário no Benner", style="Subheader.TLabel").pack(anchor="w")
        query_var = tk.StringVar(value=str(aso_item.get("manual_name") or ""))
        search_row = ttk.Frame(body)
        search_row.pack(fill="x", pady=6)
        ttk.Entry(search_row, textvariable=query_var).pack(side="left", fill="x", expand=True)
        collab_list = tk.Listbox(body, height=6, exportselection=False)
        collab_list.pack(fill="x")

        ttk.Label(body, text="2. Confirmar atendimento e data", style="Subheader.TLabel").pack(anchor="w", pady=(12, 4))
        attendance = ttk.Combobox(
            body, state="readonly",
            values=("ADMISSIONAL", "PERIÓDICO", "DEMISSIONAL", "RETORNO AO TRABALHO", "MUDANÇA DE RISCO"),
        )
        detected = str(aso_item.get("manual_attendance_type") or "").upper()
        attendance.set(detected if detected in attendance["values"] else "ADMISSIONAL")
        attendance.pack(fill="x")
        date_var = tk.StringVar(value=str(aso_item.get("manual_date") or ""))
        ttk.Entry(body, textvariable=date_var).pack(fill="x", pady=(5, 0))
        ttk.Label(body, text="Data do ASO (DD/MM/AAAA)", foreground="#52616b").pack(anchor="w")

        ttk.Label(body, text="3. Selecione os laudos para o prontuário", style="Subheader.TLabel").pack(anchor="w", pady=(14, 4))
        doc_list = tk.Listbox(body, selectmode="extended", height=12, exportselection=False)
        doc_list.pack(fill="both", expand=True)
        for index, item, path in attachable:
            label = (
                f"{path.name} | {item.get('manual_name') or item.get('employee') or 'pessoa não identificada'}"
                f" | data {item.get('manual_date') or item.get('date') or 'não lida'}"
            )
            doc_list.insert("end", label)

        status_var = tk.StringVar(value="Pesquise o funcionário e selecione um resultado.")
        ttk.Label(body, textvariable=status_var, wraplength=780).pack(anchor="w", pady=6)
        selected_collab = {"value": None}

        def perform_search():
            try:
                results = engine.search_collaborators(query_var.get(), limit=60)
            except Exception as exc:
                status_var.set(str(exc))
                return
            collaborators.clear()
            collab_list.delete(0, "end")
            for record in results:
                collaborators.append(record)
                collab_list.insert("end", f"{record['name']}  |  CPF {engine.mask_cpf(record['cpf'])}")
            status_var.set(f"{len(results)} colaborador(es) encontrado(s). Selecione o correto.")

        def select_collaborator(_event=None):
            chosen = collab_list.curselection()
            selected_collab["value"] = collaborators[chosen[0]] if chosen else None

        ttk.Button(search_row, text="Pesquisar", command=perform_search).pack(side="left", padx=(6, 0))
        collab_list.bind("<<ListboxSelect>>", select_collaborator)
        if len(query_var.get().strip()) >= 2:
            perform_search()

        def confirm_manual():
            person = selected_collab["value"]
            selected_docs = [attachable[pos][0] for pos in doc_list.curselection()]
            if not person:
                messagebox.showwarning("Funcionário", "Selecione o funcionário correto no resultado do Benner.", parent=dialog)
                return
            if not selected_docs:
                messagebox.showwarning("Laudos", "Selecione pelo menos um laudo.", parent=dialog)
                return
            if not messagebox.askyesno(
                "Confirmar montagem",
                "Confirma que visualizou o ASO, selecionou o funcionário correto e conferiu os laudos marcados?",
                parent=dialog,
            ):
                return
            try:
                manual_review.create_manual_package(
                    self.analysis, aso_index, selected_docs, person["cpf"],
                    attendance.get(), date_var.get(), True, engine,
                    confirm_outside_window=False,
                )
            except ValueError as exc:
                if "fora da janela automática" in str(exc):
                    if not messagebox.askyesno(
                        "Exceção de data",
                        f"{exc}\n\nVocê confirma visualmente a associação deste(s) exame(s) fora da janela?",
                        parent=dialog,
                    ):
                        return
                    try:
                        manual_review.create_manual_package(
                            self.analysis, aso_index, selected_docs, person["cpf"],
                            attendance.get(), date_var.get(), True, engine,
                            confirm_outside_window=True,
                        )
                    except Exception as retry_exc:
                        messagebox.showerror("Montagem manual", str(retry_exc), parent=dialog)
                        return
                else:
                    messagebox.showerror("Montagem manual", str(exc), parent=dialog)
                    return
            except Exception as exc:
                messagebox.showerror("Montagem manual", str(exc), parent=dialog)
                return
            self._save_current_analysis()
            self._refresh_central()
            self._refresh_report()
            dialog.destroy()
            messagebox.showinfo("Pacote montado", "O ASO e os laudos foram relacionados. O pacote seguirá para a confirmação final.")

        ttk.Button(body, text="MONTAR PACOTE E ANEXAR AO PRONTUÁRIO", style="Primary.TButton", command=confirm_manual).pack(fill="x", pady=(8, 0))

    def _refresh_report(self):
        self.output_tree.delete(*self.output_tree.get_children())
        if self.analysis is None:
            self.report_summary.set("O relatório de movimentação aparecerá aqui.")
            return
        unresolved = manual_review.unresolved_count(self.analysis)
        self.report_summary.set(
            f"Total: {self.analysis.get('total', 0)} | Prontos: {self.analysis.get('ready', 0)} | "
            f"Pendências: {unresolved} | Alertas de checklist: {self.analysis.get('exam_checklist_alert_count', 0)}"
        )
        for row in self.analysis.get("results", []):
            self.output_tree.insert(
                "", "end",
                values=(
                    row.get("Tipo identificado", ""),
                    row.get("Colaborador", ""),
                    row.get("Data no nome", ""),
                    row.get("Resultado", ""),
                    row.get("Destino final", ""),
                ),
            )
        self.finalize_button.configure(
            state="disabled" if self.batch_manifest.get("status") == "finished" or self.busy else "normal"
        )

    def _choose_aso_extractions(self):
        if self.analysis is None:
            return
        candidates = [
            (index, item, candidate)
            for index, item in enumerate(self.analysis.get("items", []))
            for candidate in (item.get("aso_candidates") or [])
        ]
        if not candidates:
            messagebox.showinfo("Separação de ASOs", "Nenhum ASO independente foi detectado dentro dos prontuários deste lote.")
            return

        dialog = tk.Toplevel(self.root)
        dialog.title("Selecionar páginas de ASO para separar")
        dialog.geometry("900x620")
        dialog.transient(self.root)
        dialog.grab_set()
        frame = ttk.Frame(dialog, padding=12)
        frame.pack(fill="both", expand=True)
        ttk.Label(
            frame,
            text="O prontuário completo será preservado. Marque somente as páginas que devem gerar uma cópia independente do ASO.",
            wraplength=860,
        ).pack(anchor="w", pady=(0, 10))

        vars_by_item: dict[int, list[tuple[dict, tk.BooleanVar]]] = {}
        canvas = tk.Canvas(frame, highlightthickness=0)
        scrollbar = ttk.Scrollbar(frame, orient="vertical", command=canvas.yview)
        inner = ttk.Frame(canvas)
        inner.bind("<Configure>", lambda _event: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.create_window((0, 0), window=inner, anchor="nw")
        canvas.configure(yscrollcommand=scrollbar.set)
        canvas.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")

        for item_index, item, candidate in candidates:
            bucket = vars_by_item.setdefault(item_index, [])
            row = manual_review._row_for_item(self.analysis, item)
            existing = any(
                int(chosen.get("page_index", -1)) == int(candidate.get("page_index", -2))
                for chosen in (item.get("extract_aso_pages") or [])
            )
            variable = tk.BooleanVar(value=existing)
            bucket.append((candidate, variable))
            label = (
                f"{row.get('Arquivo original') or item.get('source', '')} — "
                f"página {candidate.get('page_number')} — data {candidate.get('date')} — "
                f"{candidate.get('attendance_type') or item.get('attendance_type') or 'atendimento não identificado'}"
            )
            ttk.Checkbutton(inner, text=label, variable=variable).pack(anchor="w", pady=3)

        def save_selection():
            for item_index, values in vars_by_item.items():
                self.analysis["items"][item_index]["extract_aso_pages"] = [
                    candidate for candidate, variable in values if variable.get()
                ]
            self._save_current_analysis()
            dialog.destroy()
            messagebox.showinfo("Separação de ASOs", "Seleções salvas. O ASO independente será criado durante a movimentação final.")

        ttk.Button(frame, text="SALVAR SELEÇÃO DE PÁGINAS", style="Primary.TButton", command=save_selection).pack(fill="x", pady=(10, 0))

    def _confirm_and_move(self):
        if self.busy or self.analysis is None:
            return
        unresolved = manual_review.unresolved_count(self.analysis)
        if unresolved:
            messagebox.showwarning(
                "Central de Pendências",
                f"Existem {unresolved} item(ns) sem decisão. Resolva todos na Central antes de movimentar.",
            )
            self.notebook.select(self.tab_central)
            return
        if not messagebox.askyesno(
            "Confirmar movimentação",
            "Os documentos prontos serão movidos para os dossiês oficiais. "
            "Documentos excluídos serão removidos somente da cópia deste lote.\n\nDeseja continuar?",
        ):
            return
        if self.active_batch is None:
            return
        self._save_current_analysis()
        self._activate_batch_paths()
        self._set_busy(True)
        self.status_var.set("Movimentando documentos e gerando relatório...")
        self.progress["value"] = 65
        batch = self.active_batch
        manifest = dict(self.batch_manifest)
        analysis = self.analysis

        def work():
            try:
                self._activate_engine_paths(Path(manifest["entry_dir"]))

                def progress(fraction, message):
                    self.events.put(("progress", float(fraction), str(message)))

                result = engine.execute_movement_plan(analysis, progress_callback=progress)
                _atomic_json(batch / "movimentacao.json", result)
                manifest["status"] = "finished"
                manifest["finished_at"] = datetime.now().isoformat(timespec="seconds")
                manifest["movement_summary"] = {
                    key: value for key, value in result.items()
                    if key != "report" and isinstance(value, (str, int, float, bool, type(None)))
                }
                if result.get("report"):
                    manifest["report"] = str(result["report"])
                _atomic_json(batch / "lote.json", manifest)
                self.events.put(("movement_done", result))
            except Exception as exc:
                self.events.put(("movement_failed", str(exc)))

        threading.Thread(target=work, name="OrganizadorMovimentacao", daemon=True).start()

    def _on_movement_finished(self, result: dict):
        self.batch_manifest["status"] = "finished"
        self.batch_manifest["report"] = str(result.get("report") or "")
        self.report_path = Path(result["report"]) if result.get("report") else None
        self.report_summary.set(
            f"Movimentação concluída | Movidos: {result.get('moved', 0)} | "
            f"Pendentes preservados: {result.get('pending_moved', 0)} | "
            f"Falhas: {result.get('move_errors', 0)} | "
            f"Pacotes com ressalvas: {result.get('checklist_warning_groups', 0)}"
        )
        self.batch_manifest["movement_summary"] = {
            key: value for key, value in result.items()
            if key != "report" and isinstance(value, (str, int, float, bool, type(None)))
        }
        self._write_manifest()
        self._scan_batches()
        self.finalize_button.configure(state="disabled")
        self._refresh_report()
        self.notebook.select(self.tab_report)
        messagebox.showinfo(
            "Movimentação concluída",
            f"Movimentados: {result.get('moved', 0)}\n"
            f"Pacotes UPSEG: {result.get('clinic_groups_created', 0)}\n"
            f"Excluídos do lote: {result.get('manual_excluded', 0)}\n"
            f"Falhas: {result.get('move_errors', 0)}\n\n"
            f"Relatório: {result.get('report')}",
        )

    def _open_path(self, path: Path):
        try:
            path = Path(path)
            if not path.exists():
                raise FileNotFoundError(path)
            if os.name == "nt":
                os.startfile(str(path))
            else:
                import subprocess
                subprocess.Popen(["xdg-open", str(path)])
        except Exception as exc:
            messagebox.showerror("Abrir arquivo", str(exc))

    def _open_report(self):
        if self.report_path and self.report_path.is_file():
            self._open_path(self.report_path)
        elif self.batch_manifest.get("report"):
            self._open_path(Path(self.batch_manifest["report"]))
        else:
            messagebox.showinfo("Relatório", "Ainda não existe relatório de movimentação.")

    def _on_close(self):
        if self.busy:
            if not messagebox.askyesno(
                "Processamento em andamento",
                "O processamento está rodando. Fechar agora interrompe o OCR; os checkpoints concluídos ficam salvos para retomada.\n\nFechar mesmo assim?",
            ):
                return
        self.root.destroy()


def main():
    root = tk.Tk()
    OrganizadorDesktop(root)
    root.mainloop()


if __name__ == "__main__":
    main()
