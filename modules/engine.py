# Core engine migrated from Organizador Medicina v1.27.
# Desktop Tkinter UI was intentionally excluded; business rules are preserved.
from __future__ import annotations
import csv
from difflib import SequenceMatcher
import hashlib
import json
import os
import socket
import uuid
import re
import shutil
import sqlite3
import threading
import queue
import time
import unicodedata
import zipfile
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path, PurePosixPath
import xml.etree.ElementTree as ET
try:
    import pymupdf as fitz
except Exception:
    try:
        import fitz
    except Exception:
        fitz = None

_ocr_engine = None
_ocr_error = None
_ocr_profile = "balanced"
_ocr_fallback_active = False
_ocr_runtime_model = "PP-OCRv6 SMALL"
ENGINE_VERSION = "2.3.8"
ASO_EXAM_DATE_WINDOW_DAYS = 3
APP_DIR = Path(__file__).resolve().parent
LOCAL_APP_DIR = Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local"))) / "OrganizadorMedicina"
CONFIG_PATH = LOCAL_APP_DIR / "config.json"
DOSSIER_DIR = None
SHARED_ROOT = None
DATA_DIR = None
DB_PATH = None
LOCK_PATH = None
ENTRY_DIR = None
APP_ROOT = None
REPORT_DIR = None
PENDING_DIR = None
NS_MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
NS_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
NS = {"m": NS_MAIN, "r": NS_REL}

def db_connect():
    """Conexão SQLite conservadora para pasta compartilhada SMB (sem WAL)."""
    if DB_PATH is None:
        raise RuntimeError("A pasta compartilhada ainda não foi configurada.")
    con = sqlite3.connect(str(DB_PATH), timeout=45)
    con.execute("PRAGMA busy_timeout=45000")
    return con

def apply_config(config: dict):
    global DOSSIER_DIR, SHARED_ROOT, DATA_DIR, DB_PATH, LOCK_PATH, ENTRY_DIR, APP_ROOT, REPORT_DIR, PENDING_DIR
    dossier = Path(config["dossier_dir"]).expanduser()
    entry = Path(config["entry_dir"]).expanduser()
    app_root = Path(config["app_root"]).expanduser()
    DOSSIER_DIR = dossier
    ENTRY_DIR = entry
    APP_ROOT = app_root
    SHARED_ROOT = app_root
    DATA_DIR = app_root / "DADOS_COMPARTILHADOS"
    DB_PATH = DATA_DIR / "organizador_medicina.sqlite3"
    LOCK_PATH = DATA_DIR / "processamento.lock"
    REPORT_DIR = app_root / "RELATORIOS"
    PENDING_DIR = app_root / "PENDENTES_CONFERENCIA"

def default_config_for_dossier(dossier_dir: Path, entry_dir: Path | None = None) -> dict:
    # Estrutura solicitada pela Medicina: as duas pastas auxiliares ficam dentro do dossiê.
    return {
        "dossier_dir": str(dossier_dir),
        "entry_dir": str(entry_dir or (dossier_dir / "(ENTRADAS DOCUMENTOS)")),
        "app_root": str(dossier_dir / "(APP)"),
        "mode": "production",
    }

def config_is_usable(config: dict) -> bool:
    try:
        dossier = Path(config["dossier_dir"])
        entry = Path(config["entry_dir"])
        app_root = Path(config["app_root"])
        return dossier.is_dir() and entry.is_dir() and app_root.is_dir()
    except Exception:
        return False

def write_config(config: dict):
    LOCAL_APP_DIR.mkdir(parents=True, exist_ok=True)
    tmp = CONFIG_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, CONFIG_PATH)

def load_config() -> dict | None:
    try:
        config = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        if config_is_usable(config):
            return config
    except Exception:
        pass
    return None

def migrate_database_file(source_path: Path, target_path: Path) -> bool:
    """Copia o banco com a API de backup do SQLite, incluindo transações pendentes do WAL antigo."""
    if target_path.exists() or not source_path.exists():
        return False
    target_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with sqlite3.connect(str(source_path), timeout=45) as source, sqlite3.connect(str(target_path), timeout=45) as target:
            source.backup(target)
        return True
    except Exception:
        try:
            if target_path.exists():
                target_path.unlink()
        except Exception:
            pass
        raise

def migrate_legacy_database(shared_db_path: Path):
    """Migra uma única vez a base da pasta antiga do aplicativo para a base comum."""
    legacy = APP_DIR / "DADOS_LOCAIS" / "organizador_medicina.sqlite3"
    return migrate_database_file(legacy, shared_db_path)

def normalize_text(value: str) -> str:
    value = unicodedata.normalize("NFD", str(value or ""))
    value = "".join(ch for ch in value if unicodedata.category(ch) != "Mn")
    value = value.upper()
    value = re.sub(r"[^A-Z0-9]+", " ", value)
    return re.sub(r"\s+", " ", value).strip()

def digits_only(value: str) -> str:
    return re.sub(r"\D", "", str(value or ""))

def valid_cpf(value: str) -> bool:
    cpf = digits_only(value)
    if len(cpf) != 11 or cpf == cpf[0] * 11:
        return False
    nums = [int(x) for x in cpf]
    s1 = sum(nums[i] * (10 - i) for i in range(9))
    d1 = (s1 * 10) % 11
    if d1 == 10:
        d1 = 0
    if d1 != nums[9]:
        return False
    s2 = sum(nums[i] * (11 - i) for i in range(10))
    d2 = (s2 * 10) % 11
    if d2 == 10:
        d2 = 0
    return d2 == nums[10]

def mask_cpf(cpf: str) -> str:
    d = digits_only(cpf)
    if len(d) != 11:
        return "não identificado"
    return f"***.***.{d[6:9]}-**"

def col_index(cell_ref: str) -> int:
    letters = re.match(r"[A-Z]+", cell_ref.upper())
    if not letters:
        return 0
    result = 0
    for ch in letters.group(0):
        result = result * 26 + (ord(ch) - 64)
    return result - 1

def resolve_sheet_path(workbook_root: ET.Element, rels_root: ET.Element) -> str:
    rels = {item.attrib["Id"]: item.attrib["Target"] for item in rels_root}
    sheets = workbook_root.find(f"{{{NS_MAIN}}}sheets")
    if sheets is None or len(sheets) == 0:
        raise ValueError("A planilha não contém abas.")
    rel_id = sheets[0].attrib.get(f"{{{NS_REL}}}id")
    target = rels.get(rel_id, "")
    if not target:
        raise ValueError("Não foi possível localizar a primeira aba do Excel.")
    if target.startswith("/"):
        return target.lstrip("/")
    return str(PurePosixPath("xl") / target)

def read_xlsx_rows(path: Path):
    """Leitor focado em XLSX simples, usando somente ZIP/XML da biblioteca padrão."""
    with zipfile.ZipFile(path, "r") as zf:
        names = set(zf.namelist())
        workbook_root = ET.fromstring(zf.read("xl/workbook.xml"))
        rels_root = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
        sheet_path = resolve_sheet_path(workbook_root, rels_root)

        shared = []
        if "xl/sharedStrings.xml" in names:
            # sharedStrings do Benner é pequeno em relação à planilha; carregado uma vez.
            ss_root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            for item in ss_root.findall(f"{{{NS_MAIN}}}si"):
                shared.append("".join(t.text or "" for t in item.findall(f".//{{{NS_MAIN}}}t")))

        with zf.open(sheet_path) as sheet_file:
            for event, elem in ET.iterparse(sheet_file, events=("end",)):
                if elem.tag != f"{{{NS_MAIN}}}row":
                    continue
                row_number = int(elem.attrib.get("r", "0"))
                row = {}
                for cell in elem.findall(f"{{{NS_MAIN}}}c"):
                    ref = cell.attrib.get("r", "A1")
                    idx = col_index(ref)
                    cell_type = cell.attrib.get("t")
                    value_node = cell.find(f"{{{NS_MAIN}}}v")
                    value = value_node.text if value_node is not None else ""
                    if cell_type == "s" and value != "":
                        try:
                            value = shared[int(value)]
                        except (ValueError, IndexError):
                            value = ""
                    elif cell_type == "inlineStr":
                        value = "".join(t.text or "" for t in cell.findall(f".//{{{NS_MAIN}}}t"))
                    row[idx] = str(value or "").strip()
                elem.clear()
                if row:
                    yield row_number, row

def column_map(header_row: dict[int, str]) -> dict[str, int]:
    found = {normalize_text(v): k for k, v in header_row.items()}
    aliases = {
        "cpf": ["CPF"],
        "matricula": ["MATRICULA", "MATRÍCULA"],
        "funcionario": ["FUNCIONARIO", "FUNCIONÁRIO", "NOME"],
        "cargo": ["CARGO ATUAL", "CARGO"],
        "admissao": ["DATA ADMISSAO", "DATA ADMISSÃO"],
        "demissao": ["DATA DEMISSAO", "DATA DEMISSÃO"],
        "obra_atual": ["OBRA ATUAL"],
        "solicitacao": ["N DA SOL", "Nº DA SOL", "N DA SOL."],
        "obra_vaga": ["OBRA DA VAGA"],
    }
    result = {}
    for key, choices in aliases.items():
        for choice in choices:
            norm = normalize_text(choice)
            if norm in found:
                result[key] = found[norm]
                break
    required = ["cpf", "matricula", "funcionario"]
    missing = [k for k in required if k not in result]
    if missing:
        raise ValueError("Não encontrei as colunas obrigatórias: " + ", ".join(missing))
    return result

def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()

def init_db():
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with db_connect() as con:
        con.execute("PRAGMA journal_mode=DELETE")
        con.execute("PRAGMA busy_timeout=45000")
        con.executescript("""
        CREATE TABLE IF NOT EXISTS collaborators (
            cpf TEXT PRIMARY KEY,
            canonical_name TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS aliases (
            cpf TEXT NOT NULL,
            name_norm TEXT NOT NULL,
            name_display TEXT NOT NULL,
            occurrences INTEGER NOT NULL DEFAULT 1,
            PRIMARY KEY (cpf, name_norm)
        );
        CREATE TABLE IF NOT EXISTS contracts (
            cpf TEXT NOT NULL,
            matricula TEXT NOT NULL,
            name_display TEXT,
            cargo TEXT,
            admissao TEXT,
            demissao TEXT,
            obra_atual TEXT,
            solicitacao TEXT,
            obra_vaga TEXT,
            PRIMARY KEY (cpf, matricula)
        );
        CREATE TABLE IF NOT EXISTS imports (
            sha256 TEXT PRIMARY KEY,
            imported_at TEXT NOT NULL,
            source_name TEXT NOT NULL,
            rows_read INTEGER NOT NULL,
            valid_people INTEGER NOT NULL,
            invalid_rows INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS processed_files (
            sha256 TEXT PRIMARY KEY,
            original_name TEXT NOT NULL,
            output_path TEXT NOT NULL,
            processed_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS local_people (
            person_key TEXT PRIMARY KEY,
            cpf TEXT,
            canonical_name TEXT NOT NULL,
            folder_name TEXT NOT NULL,
            source TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS pending_document_index (
            sha256 TEXT PRIMARY KEY,
            original_name TEXT NOT NULL,
            metadata_json TEXT NOT NULL,
            indexed_at TEXT NOT NULL
        );
        """)

PENDING_INDEX_SCHEMA_VERSION = 2

def _compact_pending_metadata(info: dict) -> dict:
    """Persiste apenas metadados de associação; não guarda texto médico integral/OCR."""
    return {
        "schema_version": PENDING_INDEX_SCHEMA_VERSION,
        "doc_type": info.get("doc_type", ""),
        "class_reason": info.get("class_reason", ""),
        "exam_keys": sorted(set(info.get("exam_keys", set()))),
        "is_aso": bool(info.get("is_aso")),
        "aso_count": int(info.get("aso_count", 0) or 0),
        "clinical_form": bool(info.get("clinical_form")),
        "name": info.get("name", ""),
        "birth_date": info.get("birth_date", ""),
        "cpfs": sorted(set(info.get("cpfs", set()))),
        "cpf": info.get("cpf", ""),
        "cpf_candidates": sorted(set(info.get("cpf_candidates", set()))),
        "cpf_reason": info.get("cpf_reason", ""),
        "date": info.get("date", ""),
        "date_reason": info.get("date_reason", ""),
        "attendance_type": info.get("attendance_type", ""),
        "attendance_source": info.get("attendance_source", ""),
        "clinic_signal": bool(info.get("clinic_signal")),
        "upseg_brand_signal": bool(info.get("upseg_brand_signal")),
        "visual_radiography_candidate": bool(info.get("visual_radiography_candidate")),
        "checklist_exam_keys": sorted(set(info.get("checklist_exam_keys", set()))),
        "method": info.get("method", "OCR/texto"),
        "page_count": len(info.get("pages", [])),
        "duplicate_signature": info.get("duplicate_signature", ""),
    }

def load_pending_document_index(paths: list[Path]) -> tuple[dict, int, int]:
    """Carrega metadados compactos já indexados e informa quantos faltam indexar."""
    init_db()
    cached = {}
    reused = 0
    to_index = 0
    with db_connect() as con:
        for path in paths:
            try:
                sha = file_sha256(path)
                row = con.execute(
                    "SELECT metadata_json FROM pending_document_index WHERE sha256 = ?", (sha,)
                ).fetchone()
                if not row:
                    to_index += 1
                    continue
                metadata = json.loads(row[0])
                if metadata.get("schema_version") != PENDING_INDEX_SCHEMA_VERSION:
                    to_index += 1
                    continue
                page_count = max(0, int(metadata.get("page_count", 0) or 0))
                info = dict(metadata)
                info.update({
                    "path": path,
                    "_from_pending_index": True,
                    "pages": [""] * page_count,
                    "analysis_pages": [""] * page_count,
                    "full": "",
                    "exam_keys": set(metadata.get("exam_keys", [])),
                    "cpfs": set(metadata.get("cpfs", [])),
                    "cpf_candidates": set(metadata.get("cpf_candidates", [])),
                    "checklist_exam_keys": set(metadata.get("checklist_exam_keys", [])),
                    "requested_exam_keys": set(),
                    "requested_exam_details": {
                        "available": False, "reliable": False, "state": "sem_lista",
                        "keys": set(), "labels": [], "unmapped": [],
                        "reason": "Documento pendente indexado; não é utilizado como ASO âncora.",
                    },
                })
                cached[str(path)] = info
                reused += 1
            except Exception:
                to_index += 1
    return cached, reused, to_index

def save_pending_document_index(paths: list[Path], document_info: dict) -> int:
    """Salva apenas sinais de identidade/classificação dos PDFs pendentes; não armazena OCR integral."""
    init_db()
    saved = 0
    with db_connect() as con:
        for path in paths:
            info = document_info.get(str(path))
            if not info or info.get("error"):
                continue
            try:
                sha = file_sha256(path)
                compact = _compact_pending_metadata(info)
                con.execute(
                    "INSERT OR REPLACE INTO pending_document_index(sha256, original_name, metadata_json, indexed_at) VALUES(?,?,?,?)",
                    (sha, path.name, json.dumps(compact, ensure_ascii=False), datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
                )
                saved += 1
            except Exception:
                continue
        con.commit()
    return saved

def import_benner_xlsx(path: Path) -> dict:
    init_db()
    source_hash = file_sha256(path)
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    with db_connect() as con:
        existing = con.execute("SELECT 1 FROM imports WHERE sha256=?", (source_hash,)).fetchone()
        if existing:
            people = con.execute("SELECT COUNT(*) FROM collaborators").fetchone()[0]
            contracts = con.execute("SELECT COUNT(*) FROM contracts").fetchone()[0]
            return {"already": True, "rows": 0, "people": people, "contracts": contracts, "invalid": 0}

    row_iter = iter(read_xlsx_rows(path))
    try:
        _, header_row = next(row_iter)
    except StopIteration:
        raise ValueError("A planilha está vazia.")
    columns = column_map(header_row)

    name_counts: dict[str, Counter] = defaultdict(Counter)
    contract_records = {}
    rows_read = 0
    invalid_rows = 0

    for row_num, row in row_iter:
        rows_read += 1
        cpf_raw = row.get(columns["cpf"], "")
        cpf = digits_only(cpf_raw)
        # Excel pode remover zero inicial se o CPF tiver sido salvo como número.
        if len(cpf) == 10:
            cpf = cpf.zfill(11)
        name = row.get(columns["funcionario"], "").strip()
        if not valid_cpf(cpf) or not name:
            invalid_rows += 1
            continue
        name_norm = normalize_text(name)
        if not name_norm:
            invalid_rows += 1
            continue
        name_counts[cpf][(name_norm, name)] += 1

        matricula = row.get(columns.get("matricula", -1), "").strip() or f"SEM_MATRICULA_{row_num}"
        contract_records[(cpf, matricula)] = (
            name,
            row.get(columns.get("cargo", -1), ""),
            row.get(columns.get("admissao", -1), ""),
            row.get(columns.get("demissao", -1), ""),
            row.get(columns.get("obra_atual", -1), ""),
            row.get(columns.get("solicitacao", -1), ""),
            row.get(columns.get("obra_vaga", -1), ""),
        )

    if not name_counts:
        raise ValueError("Não encontrei registros com CPF válido e nome preenchido.")

    with db_connect() as con:
        con.execute("PRAGMA journal_mode=DELETE")
        con.execute("PRAGMA busy_timeout=45000")
        con.execute("BEGIN")
        for cpf, counter in name_counts.items():
            for (name_norm, display), occurrences in counter.items():
                con.execute("""
                    INSERT INTO aliases(cpf,name_norm,name_display,occurrences)
                    VALUES(?,?,?,?)
                    ON CONFLICT(cpf,name_norm) DO UPDATE SET
                      occurrences=aliases.occurrences+excluded.occurrences,
                      name_display=CASE WHEN excluded.occurrences > aliases.occurrences
                                        THEN excluded.name_display ELSE aliases.name_display END
                """, (cpf, name_norm, display, occurrences))
            canonical = con.execute(
                "SELECT name_display FROM aliases WHERE cpf=? ORDER BY occurrences DESC, name_norm LIMIT 1",
                (cpf,),
            ).fetchone()[0]
            con.execute("""
                INSERT INTO collaborators(cpf,canonical_name,updated_at) VALUES(?,?,?)
                ON CONFLICT(cpf) DO UPDATE SET canonical_name=excluded.canonical_name, updated_at=excluded.updated_at
            """, (cpf, canonical, now))

        con.executemany("""
            INSERT INTO contracts(cpf,matricula,name_display,cargo,admissao,demissao,obra_atual,solicitacao,obra_vaga)
            VALUES(?,?,?,?,?,?,?,?,?)
            ON CONFLICT(cpf,matricula) DO UPDATE SET
              name_display=excluded.name_display, cargo=excluded.cargo,
              admissao=excluded.admissao, demissao=excluded.demissao,
              obra_atual=excluded.obra_atual, solicitacao=excluded.solicitacao,
              obra_vaga=excluded.obra_vaga
        """, [(cpf, matricula, *vals) for (cpf, matricula), vals in contract_records.items()])

        con.execute("INSERT INTO imports VALUES(?,?,?,?,?,?)",
                    (source_hash, now, path.name, rows_read, len(name_counts), invalid_rows))
        con.commit()
        people = con.execute("SELECT COUNT(*) FROM collaborators").fetchone()[0]
        contracts = con.execute("SELECT COUNT(*) FROM contracts").fetchone()[0]

    return {"already": False, "rows": rows_read, "people": people, "contracts": contracts, "invalid": invalid_rows}

def has_imported_base() -> bool:
    if not DB_PATH.exists():
        return False
    try:
        with db_connect() as con:
            return con.execute("SELECT COUNT(*) FROM collaborators").fetchone()[0] > 0
    except sqlite3.Error:
        return False

def get_collaborator(cpf: str):
    with db_connect() as con:
        return con.execute("SELECT canonical_name FROM collaborators WHERE cpf=?", (cpf,)).fetchone()

def search_collaborators(query: str, limit: int = 50) -> list[dict]:
    """Pesquisa colaboradores no cadastro Benner para seleção manual na Central."""
    term = str(query or "").strip()
    if len(term) < 2:
        return []
    limit = max(1, min(int(limit), 100))
    like = "%" + term + "%"
    normalized_like = "%" + normalize_text(term) + "%"
    cpf_like = "%" + digits_only(term) + "%"
    with db_connect() as con:
        rows = con.execute(
            """
            SELECT DISTINCT c.cpf, c.canonical_name
            FROM collaborators AS c
            LEFT JOIN aliases AS a ON a.cpf = c.cpf
            WHERE c.canonical_name LIKE ?
               OR a.name_norm LIKE ?
               OR c.cpf LIKE ?
            ORDER BY c.canonical_name
            LIMIT ?
            """,
            (like, normalized_like, cpf_like, limit),
        ).fetchall()
    return [{"cpf": row[0], "name": row[1]} for row in rows if row and row[0] and row[1]]


def get_known_cpf_set():
    with db_connect() as con:
        return {r[0] for r in con.execute("SELECT cpf FROM collaborators")}

def local_person_exists(person_key: str) -> bool:
    with db_connect() as con:
        return con.execute("SELECT 1 FROM local_people WHERE person_key=?", (person_key,)).fetchone() is not None

def get_or_create_local_person(person_key: str, cpf: str | None, name: str, source: str) -> tuple[str, str]:
    """Mantém identidade/pasta local mesmo quando a pessoa ainda não existe no Benner."""
    clean_name = safe_filename(name)
    with db_connect() as con:
        row = con.execute(
            "SELECT canonical_name, folder_name FROM local_people WHERE person_key=?", (person_key,)
        ).fetchone()
        if row:
            return row[0], row[1]

        # Se a pessoa foi cadastrada provisoriamente apenas pelo nome, promove esse mesmo dossiê
        # para a chave CPF quando um documento posterior trouxer o CPF correspondente.
        if person_key.startswith("CPF:"):
            provisional_key = "NOME:" + normalize_text(name)
            provisional = con.execute(
                "SELECT canonical_name, folder_name FROM local_people WHERE person_key=?", (provisional_key,)
            ).fetchone()
            if provisional:
                con.execute(
                    "UPDATE local_people SET person_key=?, cpf=?, canonical_name=?, source=? WHERE person_key=?",
                    (person_key, cpf, clean_name, source, provisional_key)
                )
                return clean_name, provisional[1]

        folder_name = clean_name
        same_folder = con.execute(
            "SELECT person_key FROM local_people WHERE UPPER(folder_name)=UPPER(?)", (folder_name,)
        ).fetchall()
        if same_folder:
            # Pessoas diferentes podem ter o mesmo nome. Não misturar prontuários.
            suffix = digits_only(cpf)[-4:] if cpf else hashlib.sha1(person_key.encode("utf-8")).hexdigest()[:4].upper()
            folder_name = safe_filename(f"{clean_name} - ID {suffix}")
            serial = 2
            while con.execute("SELECT 1 FROM local_people WHERE UPPER(folder_name)=UPPER(?)", (folder_name,)).fetchone():
                folder_name = safe_filename(f"{clean_name} - ID {suffix}-{serial}")
                serial += 1

        con.execute(
            "INSERT INTO local_people(person_key,cpf,canonical_name,folder_name,source,created_at) VALUES(?,?,?,?,?,?)",
            (person_key, cpf or None, name.strip(), folder_name, source, datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
        )
        con.commit()
        return name.strip(), folder_name

def set_ocr_profile(profile: str) -> None:
    """Seleciona perfil OCR; mudar o perfil invalida apenas a instância em memória."""
    global _ocr_profile, _ocr_engine, _ocr_error, _ocr_fallback_active, _ocr_runtime_model
    normalized = str(profile or "balanced").strip().lower()
    if normalized not in {"balanced", "fast"}:
        raise ValueError("Perfil OCR inválido. Use 'balanced' ou 'fast'.")
    if normalized == _ocr_profile:
        return
    _ocr_profile = normalized
    _ocr_engine = None
    _ocr_error = None
    _ocr_fallback_active = False
    _ocr_runtime_model = "PP-OCRv6 TINY" if normalized == "fast" else "PP-OCRv6 SMALL"


def get_ocr_engine():
    """Inicializa OCR local somente quando uma página precisa de OCR."""
    global _ocr_engine, _ocr_error, _ocr_runtime_model
    if _ocr_engine is not None:
        return _ocr_engine
    if _ocr_error is not None:
        raise RuntimeError(_ocr_error)
    try:
        from rapidocr import RapidOCR
        if _ocr_profile == "fast":
            # PP-OCRv6 Tiny é menor que Small e suporta português.
            # Mantemos o classificador de orientação ligado por segurança documental.
            params = {
                "Det.model_type": "tiny",
                "Det.lang_type": "pt",
                "Rec.model_type": "tiny",
                "Rec.lang_type": "pt",
                "EngineConfig.onnxruntime.intra_op_num_threads": 2,
                "EngineConfig.onnxruntime.inter_op_num_threads": 1,
            }
            _ocr_engine = RapidOCR(params=params)
            _ocr_runtime_model = "PP-OCRv6 TINY"
        else:
            _ocr_engine = RapidOCR()
            _ocr_runtime_model = "PP-OCRv6 SMALL"
        return _ocr_engine
    except Exception as exc:
        _ocr_error = (
            "O mecanismo OCR não está instalado ou não pôde iniciar no servidor. "
            "Confira as dependências do requirements.txt e os logs da aplicação. "
            f"Detalhe: {exc}"
        )
        raise RuntimeError(_ocr_error)


def ocr_page(page, engine, np, scale=None):
    """Executa OCR local com escala definida pelo perfil de velocidade."""
    global _ocr_engine, _ocr_fallback_active, _ocr_runtime_model
    if scale is None:
        scale = 1.35 if _ocr_profile == "fast" else 2.0
    pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), colorspace=fitz.csRGB, alpha=False)
    try:
        image = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
        active_engine = _ocr_engine if _ocr_fallback_active and _ocr_engine is not None else engine
        try:
            result = active_engine(image)
        except Exception:
            # Se os pesos Tiny não puderem ser baixados/carregados, volta automaticamente
            # ao modelo Small já incluído no pacote. A aplicação continua funcionando.
            if _ocr_profile != "fast" or _ocr_fallback_active:
                raise
            from rapidocr import RapidOCR
            _ocr_engine = RapidOCR()
            _ocr_fallback_active = True
            _ocr_runtime_model = "PP-OCRv6 SMALL (fallback)"
            result = _ocr_engine(image)
        lines = getattr(result, "txts", None) if result is not None else None
        return "\n".join(str(line) for line in (lines or []) if str(line).strip())
    finally:
        # Libera os buffers grandes de imagem assim que termina cada página.
        del pix


def _page_has_large_embedded_image(page, minimum_ratio: float = 0.15) -> bool:
    """Detecta digitalizações/fotos grandes para não pular OCR complementar."""
    try:
        bounds = page.rect
        page_area = max(1.0, float(bounds.width) * float(bounds.height))
        image_area = 0.0
        seen_xrefs = set()
        for image in page.get_images(full=True):
            xref = int(image[0])
            if xref <= 0 or xref in seen_xrefs:
                continue
            seen_xrefs.add(xref)
            for rect in page.get_image_rects(xref):
                width = max(0.0, min(float(rect.x1), float(bounds.x1)) - max(float(rect.x0), float(bounds.x0)))
                height = max(0.0, min(float(rect.y1), float(bounds.y1)) - max(float(rect.y0), float(bounds.y0)))
                image_area += width * height
                if image_area / page_area >= minimum_ratio:
                    return True
        return False
    except Exception:
        # Em caso de dúvida, não pule OCR complementar.
        return True


def _ocr_needs_refinement(text: str) -> bool:
    """Só repete em resolução alta quando a leitura rápida trouxe pouco texto útil."""
    useful = len(re.sub(r"[^A-Z0-9]", "", normalize_text(text or "")))
    return useful < 65

def extract_pdf_pages(path: Path, progress_callback=None, file_index=1, file_total=1,
                      force_ocr=False, previous_pages: list[str] | None = None) -> tuple[list[str], str]:
    """Lê todas as páginas sem repetir OCR em páginas já digitalizadas nesta mesma análise.

    force_ocr=True continua aplicando OCR complementar nas páginas com camada de texto,
    importante para recuperar campos manuscritos. Quando previous_pages é fornecido,
    as páginas sem texto nativo reutilizam exatamente o resultado OCR da primeira leitura:
    elas já passaram pelo OCR normal e, se necessário, pelo refinamento 2.5.
    """
    if fitz is None:
        raise RuntimeError("PyMuPDF não está instalado ou não pôde ser carregado no servidor. Confira requirements.txt.")
    pages_text = []
    native_count = 0
    ocr_count = 0
    refined_count = 0
    reused_ocr_count = 0
    engine = None
    np = None
    with fitz.open(path) as doc:
        if doc.is_encrypted:
            raise ValueError("PDF protegido por senha")
        if len(doc) == 0:
            raise ValueError("PDF sem páginas")
        total_pages = len(doc)
        # Só reutiliza quando a quantidade de páginas confere. Em qualquer divergência,
        # mantém o comportamento conservador anterior e executa o OCR complementar.
        reusable_pages = previous_pages if previous_pages is not None and len(previous_pages) == total_pages else None
        for page_number, page in enumerate(doc, start=1):
            fraction_start = ((file_index - 1) + ((page_number - 1) / max(1, total_pages))) / max(1, file_total)
            fraction_done = ((file_index - 1) + (page_number / max(1, total_pages))) / max(1, file_total)
            if progress_callback:
                progress_callback(fraction_start, f"Arquivo {file_index}/{file_total} — lendo página {page_number}/{total_pages}")
            text = page.get_text("text") or ""
            useful_chars = len(re.sub(r"[^A-Z0-9]", "", normalize_text(text)))
            if useful_chars >= 35:
                native_count += 1

            # No perfil rápido, evita a segunda passagem em páginas digitais com texto
            # suficiente. Se houver imagem grande (página escaneada/fotografada), mantém OCR.
            if (
                force_ocr
                and _ocr_profile == "fast"
                and useful_chars >= 320
                and not _page_has_large_embedded_image(page)
            ):
                pages_text.append(text)
                if progress_callback:
                    progress_callback(
                        fraction_done,
                        f"Arquivo {file_index}/{file_total} — texto digital suficiente; OCR complementar dispensado na página {page_number}/{total_pages}",
                    )
                continue

            # A primeira leitura já executa OCR em páginas com pouco/nenhum texto nativo.
            # Repetir o mesmo modelo na mesma página, em seguida, só duplica o custo.
            # Reutiliza o resultado anterior (incluindo a tentativa de refinamento 2.5).
            if force_ocr and reusable_pages is not None and useful_chars < 35:
                pages_text.append(reusable_pages[page_number - 1] or text)
                reused_ocr_count += 1
                if progress_callback:
                    progress_callback(fraction_done, f"Arquivo {file_index}/{file_total} — OCR anterior reutilizado na página {page_number}/{total_pages}")
                continue

            if force_ocr or useful_chars < 35:
                if engine is None:
                    if progress_callback:
                        progress_callback(fraction_start, f"Arquivo {file_index}/{file_total} — inicializando OCR local")
                    engine = get_ocr_engine()
                    try:
                        import numpy as np_module
                        np = np_module
                    except Exception as exc:
                        raise RuntimeError(f"Componente de imagem necessário para OCR não está instalado: {exc}")
                if progress_callback:
                    progress_callback(fraction_start, f"Arquivo {file_index}/{file_total} — OCR da página {page_number}/{total_pages}")
                page_started = time.perf_counter()
                primary_scale = 1.35 if _ocr_profile == "fast" else 2.0
                refinement_scale = 1.85 if _ocr_profile == "fast" else 2.5
                ocr_text = ocr_page(page, engine, np, scale=primary_scale)
                ocr_count += 1
                if _ocr_needs_refinement(ocr_text):
                    if progress_callback:
                        progress_callback(fraction_start, f"Arquivo {file_index}/{file_total} — refinando OCR da página {page_number}/{total_pages}")
                    refined = ocr_page(page, engine, np, scale=refinement_scale)
                    refined_count += 1
                    if len(re.sub(r"[^A-Z0-9]", "", normalize_text(refined))) > len(re.sub(r"[^A-Z0-9]", "", normalize_text(ocr_text))):
                        ocr_text = refined
                # Mantém o texto digital e acrescenta a leitura visual: o OCR pode
                # recuperar marcações, campos manuscritos e dados que a camada PDF omite.
                combined = "\n".join(part for part in (text, ocr_text) if part and part.strip())
                pages_text.append(combined or text)
                if progress_callback:
                    elapsed = time.perf_counter() - page_started
                    progress_callback(fraction_done, f"Arquivo {file_index}/{file_total} — OCR página {page_number}/{total_pages} concluído ({elapsed:.1f}s)")
            else:
                pages_text.append(text)
                if progress_callback:
                    progress_callback(fraction_done, f"Arquivo {file_index}/{file_total} — página {page_number}/{total_pages} lida por texto")
    if native_count and ocr_count:
        method = f"Texto do PDF + OCR local ({native_count} + {ocr_count} páginas; {refined_count} refinadas)"
    elif ocr_count:
        method = f"OCR local ({ocr_count} páginas; {refined_count} refinadas)"
    else:
        method = f"Texto do PDF ({native_count} páginas)"
    if reused_ocr_count:
        method += f"; {reused_ocr_count} páginas OCR reutilizadas"
    if _ocr_profile == "fast":
        method += f"; perfil rápido ({_ocr_runtime_model})"
    return pages_text, method

EXAM_PATTERNS = {
    "AUDIOMETRIA": r"AUDIOMETR",
    "ACUIDADE_VISUAL": r"ACUIDADE\s+VISUAL|TESTE\s+DE\s+VIS[AÃ]O",
    "ESPIROMETRIA": r"ESPIROMETRIA",
    "ELETROCARDIOGRAMA": r"ELETROCARDIOGRAMA|\bECG\b",
    "ELETROENCEFALOGRAMA": r"ELETROENCEFALOGRAMA|\bEEG\b",
    "RADIOGRAFIA": r"RADIOGRAFIA|RA[I1L]?O\s*X|\bRX\s+(?:TORAX|COLUNA|QUADRIS)",
    "URINA_ACETONA": r"URINA.{0,40}ACETONA|ACETONA.{0,40}(?:URINA|URINARIA)",
    "PSICOSSOCIAL": r"AVALIACAO\s+PSICOLOGICA|AVALIACAO\s+PSICOSSOCIAL|ATESTADO\s+PSICOLOGICO",
    "EQUILIBRIO_ROMBERG": r"ROMBERG|AVALIACAO\s+DO\s+EQUILIBRIO|FUNCAO\s+CEREBELAR|VPPB",
    "HEMOGRAMA": r"\bHEMOGRAMA(?:\s+COMPLETO)?\b",
    "GAMA_GT": r"GAMA\s*GT|GAMA\s+GLUTAMILTRANSFERASE|GAMA\s+GLUTAMIL\s+TRANSFERASE",
    "GLICEMIA": r"GLICEMIA|GLICOSE\s+JEJUM|GLICOSE",
    "TGO": r"\bTGO\b|TRANSAMINASE\s+OXALACETICA",
    "TGP": r"\bTGP\b|TRANSAMINASE\s+PIRUVICA",
    "CADMIO": r"CADMIO",
    "CHUMBO": r"CHUMBO",
    "CROMO": r"CROMO",
    "MANGANES": r"MANGANES",
    "TIPAGEM_SANGUINEA": r"TIPAGEM\s+SANGUINEA|GRUPO\s+SANGUINEO|FATOR\s+RH",
    "EXAME_TOXICOLOGICO": r"TOXICOLOGICO|TOXICOLOGIA",
}

ATTENDANCE_TYPES = (
    ("MUDANÇA DE RISCO OCUPACIONAL", ("MUDANCA DE RISCO OCUPACIONAL", "MUDANCA DE RISCO")),
    ("RETORNO AO TRABALHO", ("RETORNO AO TRABALHO", "RETORNO TRABALHO")),
    ("ADMISSIONAL", ("ADMISSIONAL",)),
    ("PERIÓDICO", ("PERIODICO",)),
    ("DEMISSIONAL", ("DEMISSIONAL",)),
)

def _attendance_matches(text: str) -> list[str]:
    folded = normalize_text(text)
    found = []
    for canonical, aliases in ATTENDANCE_TYPES:
        if any(re.search(r"(?<![A-Z0-9])" + re.escape(alias) + r"(?![A-Z0-9])", folded) for alias in aliases):
            found.append(canonical)
    return found

def extract_attendance_type(text: str) -> tuple[str, str]:
    """Identifica o tipo do atendimento pelo campo explícito, marcação do ASO ou indicação clínica.

    Retorna (categoria, origem). Quando o documento lista várias opções sem indicar
    qual foi marcada, não escolhe nenhuma por aproximação.
    """
    raw_lines = [line.strip() for line in (text or "").splitlines() if line.strip()]
    folded_lines = [fold_keep_punctuation(line) for line in raw_lines]

    # 1) No formulário de ASO, prioriza a opção efetivamente marcada.
    selected = []
    selected_patterns = [
        ("MUDANÇA DE RISCO OCUPACIONAL", r"MUDAN[CÇ]A\s+DE\s+RISCO(?:\s+OCUPACIONAL)?"),
        ("RETORNO AO TRABALHO", r"RETORNO\s+AO\s+TRABALHO"),
        ("ADMISSIONAL", r"ADMISSIONAL"),
        ("PERIÓDICO", r"PERI[ÓO]DICO"),
        ("DEMISSIONAL", r"DEMISSIONAL"),
    ]
    for line in folded_lines:
        for canonical, pattern in selected_patterns:
            marker = re.search(
                r"(?:\(\s*[Xx×✓✔]\s*\)|\[\s*[Xx×✓✔]\s*\])\s*" + pattern + r"(?![A-Z])",
                line,
            )
            if marker:
                selected.append(canonical)
    selected = list(dict.fromkeys(selected))
    if len(selected) == 1:
        return selected[0], "opção marcada no formulário ASO"
    if len(selected) > 1:
        return "", "mais de uma opção de atendimento aparece marcada no ASO"

    # 2) Campos explícitos em laudos UPSEG e Ficha Clínica: Tipo de Exame / Indicação.
    for index, line in enumerate(folded_lines):
        if re.search(r"\b(?:TIPO\s+(?:DO\s+)?EXAME|TIPO\s+DE\s+ATENDIMENTO|INDICACAO|FINALIDADE)\b", line):
            context = " ".join(folded_lines[index:index + 3])
            matches = _attendance_matches(context)
            if len(matches) == 1:
                return matches[0], "campo explícito de tipo/indicação do exame"
            if len(matches) > 1:
                # A linha de Ficha Clínica às vezes inclui lista de opções; não adivinhar.
                continue

    # 3) Fallback conservador: só aceita quando o documento inteiro contém uma categoria única.
    # Formulários internos podem ter o campo "ÚLT. PERIÓDICO" (data do exame anterior).
    # Esse rótulo não descreve o atendimento atual e não pode contrariar o ASO.
    fallback_lines = [
        line for line in folded_lines
        if not re.search(r"\bULTI(?:MO)?\s*\.?\s+PERIODICO\b", line)
    ]
    all_matches = _attendance_matches(" ".join(fallback_lines))
    if len(all_matches) == 1:
        return all_matches[0], "único tipo de atendimento mencionado no documento"
    return "", "tipo de atendimento não identificado de forma inequívoca"

def attendance_folder_path(employee_folder: Path, attendance_type: str, date_display: str) -> Path:
    """Subpasta de um atendimento específico; datas distintas nunca são misturadas."""
    label = attendance_type or "ATENDIMENTO NÃO IDENTIFICADO"
    return employee_folder / safe_filename(f"{label} - {date_display}")

def page_is_aso(text: str) -> bool:
    content = normalize_text(text)
    has_title = "ATESTADO DE SAUDE OCUPACIONAL" in content
    has_aso_structure = "RISCOS OCUPACIONAIS" in content and ("APTO" in content or "INAPTO" in content)
    return has_title or (re.search(r"\bASO\b", content) is not None and has_aso_structure)

def page_is_clinical_form(text: str) -> bool:
    content = normalize_text(text)
    return any(term in content for term in (
        "FICHA CLINICA", "FICHA DE AVALIACAO CLINICA", "ANAMNESE FISICA",
        "HISTORICO OCUPACIONAL", "ESTILO DE VIDA E ANTECEDENTES",
    ))

def page_is_spirometry(text: str) -> bool:
    """Reconhece espirometria por título ou conjunto de parâmetros, inclusive em inglês."""
    content = normalize_text(text)
    spirometry_headings = (
        "ESPIROMETRIA",
        "TESTE DE FUNCAO PULMONAR",
        "TESTE DE FUNCOES PULMONARES",
        "RESULTADOS DO TESTE DE FUNCAO PULMONAR",
        "RESULTADOS DO TESTE DE FUNCOES PULMONARES",
        "RESULTADOS DE TESTE DE FUNCOES PULMONARES",
        "RESULTADOS DE TESTE DE FUNCAO PULMONAR",
    )
    if any(heading in content for heading in spirometry_headings):
        return True

    # Muitos equipamentos internacionais imprimem apenas "Analysis Report".
    # Exigimos vários marcadores fisiológicos para não confundir outros relatórios.
    markers = [
        r"\bFVC\b", r"\bFEV1\b", r"\bPEF\b", r"\bFEF25\b",
        r"\bFEF50\b", r"\bFEF75\b", r"\bFEF2575\b",
        r"\bFLOW SPEED\b", r"\bFLOW VOLUME\b", r"\bFEV1 FVC\b",
    ]
    marker_count = sum(bool(re.search(pattern, content)) for pattern in markers)
    has_report_heading = "ANALYSIS REPORT" in content or "PULMONARY FUNCTION" in content
    return marker_count >= 4 and (has_report_heading or marker_count >= 5)

def page_exam_keys(text: str) -> set[str]:
    """Detecta títulos/assuntos de laudos na página; não considera página que é ASO."""
    if page_is_aso(text):
        return set()
    content = normalize_text(text)
    keys = {key for key, pattern in EXAM_PATTERNS.items() if re.search(pattern, content)}
    if page_is_spirometry(text):
        keys.add("ESPIROMETRIA")
    # Cobertura para clínicas/tipos de laudo novos: título de exame/laudo não mapeado.
    # Só entra como categoria genérica quando há linguagem de resultado/conclusão.
    has_result_language = any(term in content for term in (
        "RESULTADO", "CONCLUSAO", "PARECER", "LAUDO", "APTO", "NORMAL",
    ))
    if not keys and has_result_language:
        for line in text.splitlines()[:35]:
            nline = normalize_text(line)
            if len(nline) < 9:
                continue
            if re.match(r"^(?:EXAME|LAUDO|RESULTADO\s+(?:DO|DE)\s+EXAME|AVALIACAO|TESTE\s+DE)\b", nline):
                if "ATESTADO DE SAUDE OCUPACIONAL" not in nline and "FICHA CLINICA" not in nline:
                    # Só usa título de abertura da página; não transforma observações do corpo em exame.
                    title = re.sub(r"\b(?:EXAME|LAUDO|RESULTADO|DE|DO|DA|DOS|DAS)\b", "", nline)
                    title = re.sub(r"\s+", " ", title).strip()
                    if len(title) >= 5:
                        keys.add("OUTRO:" + title[:65])
                        break
    return keys

def term_document_signals(filename: str, pages_text: list[str]) -> tuple[bool, str]:
    """Reconhece termos mesmo quando o OCR falha no título, usando nome + conteúdo corroborativo."""
    full = normalize_text("\n".join(pages_text))
    name = normalize_text(Path(filename).stem)

    # Títulos usados pela Passaúra e variações comuns de OCR.
    title_patterns = (
        r"\bTERMO DE ALTERACAO\b",
        r"\bTERMO ALTERACAO\b",
        r"\bTERMO DE ALTERACAO DE EXAMES ASOS\b",
        r"\bTERMO DE ALTERACAO DE EXAMES",
    )
    if any(re.search(pattern, full) for pattern in title_patterns):
        return True, "Título/conteúdo de termo de alteração identificado"

    filename_is_term = bool(re.search(r"\bTERMO\b", name) and re.search(r"\bALTERACAO\b", name))
    if filename_is_term:
        # O título do arquivo é uma pista forte, mas exigimos elementos internos
        # do formulário para não classificar um PDF renomeado por engano.
        cues = (
            "DECLARO PARA TODOS OS FINS",
            "ALTERACOES DO DIAGNOSTICO",
            "DESCRICAO DO DIAGNOSTICO",
            "ASSINATURA CANDIDATO",
            "ASSINATURA MEDICA DO TRABALHO",
            "RESULTADOS DOS EXAMES",
        )
        found = [cue for cue in cues if cue in full]
        if len(found) >= 2:
            return True, "Nome do arquivo indica termo e conteúdo contém elementos característicos do formulário"
        return False, "Nome do arquivo sugere termo de alteração, mas o conteúdo OCR não trouxe confirmação suficiente"

    return False, "Termo de alteração não identificado"

def page_is_docusign_appendix(text: str) -> bool:
    """Identifica páginas de certificado/termos DocuSign anexadas ao ASO, não exames clínicos."""
    content = normalize_text(text)
    docusign_signals = (
        "CERTIFICADO DE CONCLUSAO",
        "IDENTIFICACAO DE ENVELOPE",
        "ELECTRONIC RECORD AND SIGNATURE DISCLOSURE",
        "EVENTOS DO SIGNATARIO",
        "EVENTOS DE RESUMO DO ENVELOPE",
        "TERMOS DE ASSINATURA E REGISTRO ELETRONICO",
        "UNLESS YOU TELL US OTHERWISE IN ACCORDANCE WITH THE PROCEDURES",
        "GETTING PAPER COPIES",
        "WITHDRAWING YOUR CONSENT",
        "HOW TO CONTACT IRMAOS PASSAURA",
        "TO REQUEST PAPER COPIES",
        "REQUIRED HARDWARE AND SOFTWARE",
        "ACKNOWLEDGING YOUR ACCESS AND CONSENT",
        "BY SELECTING THE CHECK BOX",
    )
    has_docusign_marker = any(signal in content for signal in docusign_signals)
    # Não descarta uma página clínica que por acaso tenha um selo/ID DocuSign.
    return has_docusign_marker and not page_is_aso(text) and not page_is_clinical_form(text) and not page_exam_keys(text)

def pages_for_document_analysis(pages_text: list[str]) -> list[str]:
    """Remove somente páginas administrativas DocuSign; preserva o PDF original e a contagem real."""
    filtered = [page for page in pages_text if not page_is_docusign_appendix(page)]
    return filtered or pages_text

def classify_pages(filename: str, pages_text: list[str]) -> tuple[str | None, str, set[str], int, int]:
    """Classifica pelo conteúdo de todas as páginas, nunca pela quantidade de páginas."""
    original_page_count = len(pages_text)
    analysis_pages = pages_for_document_analysis(pages_text)
    full = normalize_text("\n".join(analysis_pages))
    is_term, term_reason = term_document_signals(filename, analysis_pages)
    if is_term:
        if original_page_count <= 2:
            return "TERMO DE ALTERACAO", term_reason + "; dentro do limite de 1 a 2 páginas", set(), 0, 0
        return None, f"{term_reason}, mas o arquivo tem {original_page_count} páginas (padrão permitido: até 2); conferir manualmente", set(), 0, 0
    if term_reason.startswith("Nome do arquivo sugere termo"):
        return None, term_reason + "; conferir manualmente", set(), 0, 0

    aso_pages = sum(1 for page in pages_text if page_is_aso(page))
    clinical_form = any(page_is_clinical_form(page) for page in analysis_pages)
    exam_keys = set()
    for page in analysis_pages:
        exam_keys.update(page_exam_keys(page))

    # Um ASO pode mencionar muitos exames em sua tabela. Essa página é ignorada
    # na contagem de laudos; só contam os relatórios efetivos em páginas separadas.
    exam_count = len(exam_keys)
    if aso_pages:
        if exam_count >= 2 or (clinical_form and exam_count >= 1):
            reason = f"Pacote com ASO + {exam_count} tipo(s) de laudo/exame independente(s)"
            return "PRONTUARIO", reason, exam_keys, aso_pages, int(clinical_form)
        if exam_count == 0:
            return "ASO", "ASO identificado sem laudos/exames independentes anexados", exam_keys, aso_pages, int(clinical_form)
        return None, "ASO acompanhado de apenas um tipo de laudo; confirmar classificação", exam_keys, aso_pages, int(clinical_form)

    if exam_count >= 2 or (clinical_form and exam_count >= 1):
        reason = f"Pacote com {exam_count} tipo(s) de laudo/exame independente(s), sem ASO"
        return "PRONTUARIO", reason, exam_keys, aso_pages, int(clinical_form)

    # Audiometria e espirometria podem chegar como laudos individuais.
    # Nesses dois casos, o próprio título/conteúdo do exame é suficiente para classificar.
    # Outros exames isolados continuam indo para conferência manual.
    if exam_count == 1 and exam_keys == {"AUDIOMETRIA"}:
        return "AUDIOMETRIA", "Laudo de audiometria isolado identificado pelo conteúdo", exam_keys, aso_pages, int(clinical_form)
    if exam_count == 1 and exam_keys == {"ESPIROMETRIA"}:
        return "ESPIROMETRIA", "Laudo de espirometria isolado identificado pelo conteúdo", exam_keys, aso_pages, int(clinical_form)
    if exam_count == 1 and exam_keys == {"HEMOGRAMA"}:
        return "HEMOGRAMA", "Laudo de hemograma isolado identificado pelo conteúdo", exam_keys, aso_pages, int(clinical_form)

    # O nome do arquivo é somente uma pista para revisão, nunca prova suficiente.
    name_hint = normalize_text(filename)
    if "PRONTUARIO" in name_hint or "FICHA CLINICA" in name_hint or name_hint.startswith("FC ") or name_hint.startswith("FC-"):
        return None, "Nome do arquivo sugere prontuário, mas o conteúdo não confirmou pacote de exames", exam_keys, aso_pages, int(clinical_form)
    if exam_count == 1:
        return None, "Foi detectado somente um tipo de exame isolado; confirmar classificação", exam_keys, aso_pages, int(clinical_form)
    return None, "Não foi possível confirmar ASO ou pacote de prontuário pelo conteúdo", exam_keys, aso_pages, int(clinical_form)

def extract_valid_cpfs(text: str) -> set[str]:
    candidates = set()
    pattern = re.compile(r"(?<!\d)(?:\d{3}[.\s]?\d{3}[.\s]?\d{3}[-\s]?\d{2})(?!\d)")
    for match in pattern.findall(text):
        cpf = digits_only(match)
        if valid_cpf(cpf):
            candidates.add(cpf)
    return candidates

def extract_labeled_cpfs(text: str) -> set[str]:
    """Prioriza CPFs identificados por rótulo ou pela declaração pessoal do termo Passaúra."""
    result = set()
    for match in re.finditer(r"\bC\s*\.?\s*P\s*\.?\s*F\s*\.?\s*[:\-]?\s*([0-9.\-\s]{11,22})", text, re.IGNORECASE):
        result.update(extract_valid_cpfs(match.group(1)))
    # No termo interno, nome e CPF às vezes são separados por quebra de linha no PDF/OCR.
    flat = re.sub(r"\s+", " ", text)
    declaration = re.search(
        r"\bEU\s*,?\s*[A-ZÀ-Ý][A-ZÀ-Ý' ]{8,}?\s+(?:CPF\s*[:\-]?\s*)?([0-9]{3}[.\s]?[0-9]{3}[.\s]?[0-9]{3}[-\s]?[0-9]{2})",
        flat, re.IGNORECASE
    )
    if declaration:
        result.update(extract_valid_cpfs(declaration.group(1)))
    return result

def extract_person_names(text: str) -> set[str]:
    names = set()
    labels = r"NOME\s+DO\s+COLABORADOR|NOME\s+DO\s+FUNCION[AÁ]RIO|NOME|NAME|PATIENT|PACIENTE|FUNCION[AÁ]RIO|COLABORADOR|AVALIADO|AVALIADA|SOLICITANTE|IDENTIFICA[CÇ][AÃ]O"
    for line in text.splitlines():
        match = re.search(rf"^\s*(?:\d+\s*[-.)]\s*)?(?:{labels})\b\s*[:\-]?\s*(.*)$", line, re.IGNORECASE)
        if not match:
            continue
        value = match.group(1)
        value = re.split(r"\b(?:CPF|IDENTIDADE|REGISTRO|DATA|IDADE|SEXO|EMPRESA|CARGO|ATENDIMENTO|ABERTURA)\b", value, flags=re.IGNORECASE)[0]
        value = re.sub(r"[^A-Za-zÀ-ÿ' ]", " ", value)
        value = re.sub(r"\s+", " ", value).strip()
        norm = normalize_text(value)
        if len(norm.split()) >= 2 and len(norm) >= 8:
            names.add(norm)
    return names

def get_alias_names(cpf: str) -> set[str]:
    with db_connect() as con:
        rows = con.execute("SELECT name_norm FROM aliases WHERE cpf=?", (cpf,)).fetchall()
    return {r[0] for r in rows if r and r[0]}

def find_cpf_by_exact_name(name: str) -> set[str]:
    """Retorna CPFs apenas quando o nome exato aponta para cadastro único."""
    norm = normalize_text(name)
    if not norm:
        return set()
    with db_connect() as con:
        rows = con.execute("SELECT DISTINCT cpf FROM aliases WHERE name_norm=?", (norm,)).fetchall()
    return {r[0] for r in rows if r and r[0]}

def find_cpfs_by_name_tokens(name: str) -> set[str]:
    """Busca candidatos quando o PDF traz nome + sobrenome, mas omite nomes intermediários."""
    norm = normalize_text(name)
    tokens = norm.split()
    if len(tokens) < 2:
        return set()
    matches = set()
    with db_connect() as con:
        rows = con.execute("SELECT DISTINCT cpf, name_norm FROM aliases").fetchall()
    # Exige os termos na mesma ordem e em sequência. Ex.: WILLIAN DE SOUZA
    # não pode apontar para qualquer pessoa que tenha WILLIAN e SOUZA em partes distantes do nome.
    for cpf, alias in rows:
        alias_tokens = str(alias).split()
        width = len(tokens)
        if any(alias_tokens[i:i + width] == tokens for i in range(max(0, len(alias_tokens) - width + 1))):
            matches.add(cpf)
    return matches

def filename_person_hint(filename: str) -> str:
    """Extrai um possível nome do arquivo, mas ignora nomes genéricos de scanner/anexo."""
    norm = normalize_text(Path(filename).stem)
    generic = (
        r"DOCUMENTO(?:\s+\d+)?", r"DOC(?:UMENT)?(?:\s+\d+)?", r"ARQUIVO(?:\s+\d+)?",
        r"FILE(?:\s+\d+)?", r"SCAN(?:NED)?(?:\s+\d+)?", r"SCANNER(?:\s+\d+)?",
        r"IMAGE(?:\s+\d+)?", r"IMG(?:\s+\d+)?", r"PDF(?:\s+\d+)?", r"ANEXO(?:\s+\d+)?",
    )
    if not norm or any(re.fullmatch(pattern, norm) for pattern in generic):
        return ""
    if re.fullmatch(r"[A-F0-9]{12,}", norm.replace(" ", "")):
        return ""
    norm = re.sub(
        r"^(?:PRONTUARIO(?: MEDICO)?|FICHA CLINICA|TERMO DE ALTERACAO|TERMO ALTERACAO|"
        r"ESPIROMETRIA|ESP|AUDIOMETRIA|AUD|HEMOGRAMA(?: COMPLETO)?|ASO|FC)\s*[-_]*\s*", "", norm
    )
    norm = re.sub(r"\b\d{1,2}\s+\d{1,2}\s+\d{2,4}\b", " ", norm)
    norm = re.sub(r"\b(?:PRONTUARIO|ASO|ESPIROMETRIA|AUDIOMETRIA|HEMOGRAMA|HEMOGRAMA COMPLETO|TERMO DE ALTERACAO)\b", " ", norm)
    norm = re.sub(r"\s+", " ", norm).strip()
    if re.fullmatch(r"(?:DOCUMENTO|ARQUIVO|SCAN|IMAGE|IMG|PDF)(?:\s+\d+)?", norm):
        return ""
    return norm

def extract_subject_name(filename: str, pages_text: list[str]) -> tuple[str | None, str]:
    """Extrai o trabalhador; também combina campos separados Name/Nome + Surname/Sobrenome."""
    occurrences = Counter()
    strong_names = set()
    composed_names = set()
    labels = r"NOME\s+DO\s+COLABORADOR|NOME\s+DO\s+FUNCION[AÁ]RIO|NOME|NAME|PATIENT|PACIENTE|FUNCION[AÁ]RIO|COLABORADOR|AVALIADO|AVALIADA|IDENTIFICA[CÇ][AÃ]O"

    for page in pages_text:
        page_names = set()
        given_names = []
        surnames = []
        lines = page.splitlines()
        for line_index, line in enumerate(lines):
            # Campos internacionais de espirometria podem separar nome e sobrenome.
            field_match = re.search(r"^\s*(NAME|NOME|SURNAME|SOBRENOME)\s*[:\-]?\s*(.*?)\s*$", line, re.IGNORECASE)
            if field_match:
                field_label = normalize_text(field_match.group(1))
                value = field_match.group(2)
                if not value:
                    for next_line in lines[line_index + 1:line_index + 3]:
                        candidate = next_line.strip()
                        if candidate and not re.match(r"^(?:NAME|NOME|SURNAME|SOBRENOME|DATA|AGE|IDADE|SEX|SEXO)\b", normalize_text(candidate)):
                            value = candidate
                            break
                value = re.split(r"\b(?:CPF|IDENTIDADE|RG|REGISTRO|DATA|IDADE|SEXO|EMPRESA|CARGO|ATENDIMENTO|ABERTURA|IDCARD|MATRICULA|CODIGO|COD)\b", value, flags=re.IGNORECASE)[0]
                value = re.sub(r"[^A-Za-zÀ-ÿ' ]", " ", value)
                value = re.sub(r"\s+", " ", value).strip()
                if value:
                    if field_label in {"NAME", "NOME"}:
                        given_names.append(value)
                    else:
                        surnames.append(value)

            match = re.search(rf"^\s*(?:\d+\s*[-.)]\s*)?(?:{labels})\b\s*[:\-]?\s*(.*)$", line, re.IGNORECASE)
            value = match.group(1) if match else ""
            if not value and re.fullmatch(rf"\s*(?:\d+\s*[-.)]\s*)?(?:{labels})\s*[:\-]?\s*", line, re.IGNORECASE):
                for next_line in lines[line_index + 1:line_index + 6]:
                    folded_next = normalize_text(next_line)
                    if not folded_next or re.match(r"^(FUNCAO|EMPRESA|IDADE|SEXO|CPF|DATA|ASSINATURA)\b", folded_next):
                        continue
                    # Não aceita instruções/nomes de clínica como nome do trabalhador.
                    candidate = re.sub(r"[^A-Za-zÀ-ÿ' ]", " ", next_line)
                    candidate = re.sub(r"\s+", " ", candidate).strip()
                    if len(normalize_text(candidate).split()) >= 2 and not re.search(r"IRMAOS PASSAURA|UPSEG|MEDICINA DO TRABALHO", normalize_text(candidate)):
                        value = candidate
                        break
            if value:
                value = re.split(
                    r"\b(?:CPF|IDENTIDADE|RG|REGISTRO|DATA|IDADE|SEXO|EMPRESA|CARGO|ATENDIMENTO|ABERTURA|IDCARD|MATRICULA)\b",
                    value, flags=re.IGNORECASE
                )[0]
                value = re.sub(r"\s+-\s+I\s+PASSAURA\b.*$", "", value, flags=re.IGNORECASE)
                value = re.sub(r"\s+IRM[AÃ]OS?\s+PASSA[UÚ]RA\b.*$", "", value, flags=re.IGNORECASE)
                value = re.sub(r"[^A-Za-zÀ-ÿ' ]", " ", value)
                value = re.sub(r"\s+", " ", value).strip()
                normalized = normalize_text(value)
                if len(normalized.split()) >= 2 and len(normalized) >= 8:
                    page_names.add(normalized)

            # Termo da Passaúra: "Eu, NOME COMPLETO, CPF".
            eu_match = re.search(
                r"\bEU\s*,?\s*([A-ZÀ-Ý][A-ZÀ-Ý' ]{8,}?)\s*,?\s+(?:CPF\s*[:\-]?\s*)?[0-9]{3}[.\s]?[0-9]{3}[.\s]?[0-9]{3}[-\s]?[0-9]{2}",
                line, re.IGNORECASE
            )
            if eu_match:
                normalized = normalize_text(eu_match.group(1))
                if len(normalized.split()) >= 2:
                    page_names.add(normalized)

        # Termo Passaúra: o PDF pode quebrar a declaração entre o nome e o CPF.
        flat_page = re.sub(r"\s+", " ", page)
        eu_page_match = re.search(
            r"\bEU\s*,?\s*([A-ZÀ-Ý][A-ZÀ-Ý' ]{8,}?)\s+(?:CPF\s*[:\-]?\s*)?[0-9]{3}[.\s]?[0-9]{3}[.\s]?[0-9]{3}[-\s]?[0-9]{2}",
            flat_page, re.IGNORECASE
        )
        if eu_page_match:
            normalized = normalize_text(eu_page_match.group(1))
            if len(normalized.split()) >= 2:
                page_names.add(normalized)

        # Combina apenas quando os dois campos separados estão claramente presentes.
        if given_names and surnames:
            given = normalize_text(given_names[0])
            surname = normalize_text(surnames[0])
            combined = normalize_text(given + " " + surname)
            if len(combined.split()) >= 2:
                page_names.add(combined)
                composed_names.add(combined)
        for name in page_names:
            occurrences[name] += 1
            strong_names.add(name)

    file_hint = filename_person_hint(filename)
    file_tokens = set(file_hint.split()) if file_hint else set()
    if len(file_tokens) >= 2:
        matching = [name for name in strong_names if file_tokens.issubset(set(name.split()))]
        if len(matching) == 1:
            return matching[0], "Nome identificado no documento e confirmado pelo nome do arquivo"

    # Prefere nomes completos; descarta fragmentos de campo como apenas "DE SOUZA".
    full_names = {name for name in strong_names if len(name.split()) >= 2 and len(name.split()) >= 3 or len(name.split()) >= 2 and not all(t in {"DE", "DA", "DO", "DOS", "DAS"} for t in name.split())}
    if len(full_names) == 1:
        chosen = next(iter(full_names))
        if chosen in composed_names:
            return chosen, "Nome composto a partir dos campos Nome + Sobrenome do documento"
        return chosen, "Nome identificado em campo próprio do documento"

    if full_names:
        ranked = sorted(occurrences.items(), key=lambda item: (item[1], len(item[0])), reverse=True)
        ranked = [item for item in ranked if item[0] in full_names]
        if ranked and (len(ranked) == 1 or (ranked[0][1] >= 2 and ranked[0][1] > ranked[1][1])):
            return ranked[0][0], "Nome predominante nos cabeçalhos do documento"
        if len(file_tokens) >= 2:
            matching = [name for name in full_names if file_tokens.issubset(set(name.split()))]
            if len(matching) == 1:
                return matching[0], "Nome do documento confirmado pelo nome do arquivo"
        return None, "Mais de um nome de pessoa encontrado; identidade precisa de conferência"

    if len(file_tokens) >= 2:
        return file_hint, "Nome obtido do nome do arquivo; não havia campo de nome legível no PDF"
    return None, "Nome completo do colaborador não identificado"

def names_match(name_a: str, name_b: str) -> bool:
    a, b = normalize_text(name_a), normalize_text(name_b)
    if not a or not b:
        return False
    if a == b:
        return True
    ta, tb = set(a.split()), set(b.split())
    token_score = len(ta & tb) / max(1, len(ta | tb))
    sequence_score = SequenceMatcher(None, a, b).ratio()
    return token_score >= 0.80 or sequence_score >= 0.90

def name_tokens_compatible(name_a: str, name_b: str) -> bool:
    """Permite nome parcial do laudo quando todos os nomes relevantes existem no cadastro."""
    ignored = {"DE", "DA", "DO", "DOS", "DAS", "E"}
    a = {token for token in normalize_text(name_a).split() if len(token) > 1 and token not in ignored}
    b = {token for token in normalize_text(name_b).split() if len(token) > 1 and token not in ignored}
    return len(a) >= 2 and a.issubset(b)

def select_employee_cpf(pages_text: list[str], known_cpfs: set[str]) -> tuple[str | None, set[str], str]:
    """Cruza CPF com nome do paciente e base Benner para evitar CPF de médico/clínica."""
    scores = Counter()
    all_candidates = set()
    name_hits = Counter()
    label_hits = Counter()
    for page_text in pages_text:
        page_cpfs = extract_valid_cpfs(page_text)
        labelled = extract_labeled_cpfs(page_text)
        names = extract_person_names(page_text)
        all_candidates.update(page_cpfs)
        for cpf in page_cpfs:
            # Frequência em páginas diferentes é um indício, não uma prova isolada.
            scores[cpf] += 1
            if cpf in labelled:
                scores[cpf] += 4
                label_hits[cpf] += 1
            if cpf in known_cpfs:
                scores[cpf] += 2
                aliases = get_alias_names(cpf)
                if any(names_match(n, alias) for n in names for alias in aliases):
                    scores[cpf] += 10
                    name_hits[cpf] += 1

    known_candidates = [cpf for cpf in all_candidates if cpf in known_cpfs]
    candidates = known_candidates or list(all_candidates)
    if not candidates:
        return None, set(), "Nenhum CPF válido encontrado"
    if len(candidates) == 1:
        cpf = candidates[0]
        return cpf, {cpf}, "Único CPF válido" if cpf not in known_cpfs else "Único CPF da base Benner"

    ranked = sorted(candidates, key=lambda x: (scores[x], name_hits[x], label_hits[x]), reverse=True)
    first, second = ranked[0], ranked[1]
    # Se houve correspondência do nome com o cadastro, ela pode desempatar CPFs
    # auxiliares (médicos, clínicas, assinaturas). Sem margem suficiente, revisa.
    if scores[first] > scores[second] and (name_hits[first] > name_hits[second] or scores[first] - scores[second] >= 4):
        return first, {first}, "CPF escolhido por recorrência/rótulo e correspondência com nome Benner"
    return None, set(candidates), "Mais de um CPF candidato sem correspondência suficientemente segura"

def select_cpf_by_exact_name_fallback(filename: str, pages_text: list[str]) -> tuple[str | None, str]:
    """Fallback conservador: só aceita nome que coincida exatamente com um único CPF no Benner."""
    hints = set()
    hints.update(extract_person_names("\n".join(pages_text)))
    file_hint = filename_person_hint(filename)
    if len(file_hint.split()) >= 2:
        hints.add(file_hint)
    matches = set()
    matched_by = []
    for hint in hints:
        found = find_cpf_by_exact_name(hint)
        if len(found) == 1:
            matches.update(found)
            matched_by.append(hint)
        elif len(found) > 1:
            return None, "Nome identificado, mas consta para mais de um CPF no Benner"
    if len(matches) == 1:
        return next(iter(matches)), "CPF não legível; nome exato do documento/arquivo coincide com um único cadastro Benner"
    if len(matches) > 1:
        return None, "Nomes encontrados apontam para CPFs diferentes; conferir manualmente"
    return None, "Não foi possível identificar CPF nem nome exato no cadastro Benner"

def safe_filename(name: str) -> str:
    name = re.sub(r'[<>:"/\\|?*]', "", name)
    name = name.strip().rstrip(".")
    return name[:150] or "COLABORADOR_SEM_NOME"

def parse_date_tokens(text: str) -> list[str]:
    """Extrai datas calendariamente válidas e devolve ISO YYYY-MM-DD."""
    found = []
    # Formatos brasileiros comuns: DD/MM/AAAA, DD-MM-AA, DD.MM.AAAA.
    for match in re.finditer(r"(?<!\d)(\d{1,2})[./-](\d{1,2})[./-](\d{2,4})(?!\d)", text):
        day, month, year = map(int, match.groups())
        if year < 100:
            current_yy = datetime.now().year % 100
            year = 2000 + year if year <= current_yy + 5 else 1900 + year
        try:
            parsed = datetime(year, month, day)
        except ValueError:
            continue
        if parsed.year < 1900 or parsed.year > datetime.now().year + 2:
            continue
        found.append(parsed.strftime("%Y-%m-%d"))
    # Datas por extenso em português: 07 de Janeiro de 2026.
    month_map = {
        "JANEIRO": 1, "FEVEREIRO": 2, "MARCO": 3, "ABRIL": 4,
        "MAIO": 5, "JUNHO": 6, "JULHO": 7, "AGOSTO": 8,
        "SETEMBRO": 9, "OUTUBRO": 10, "NOVEMBRO": 11, "DEZEMBRO": 12,
    }
    folded = fold_keep_punctuation(text)
    for match in re.finditer(r"(?<!\d)(\d{1,2})\s+DE\s+([A-ZÇ]+)\s+DE\s+(\d{4})(?!\d)", folded):
        day = int(match.group(1))
        month = month_map.get(normalize_text(match.group(2)))
        year = int(match.group(3))
        if not month:
            continue
        try:
            parsed = datetime(year, month, day)
        except ValueError:
            continue
        if 1900 <= parsed.year <= datetime.now().year + 2:
            found.append(parsed.strftime("%Y-%m-%d"))

    # ISO: YYYY-MM-DD.
    for match in re.finditer(r"(?<!\d)(20\d{2})-(\d{1,2})-(\d{1,2})(?!\d)", text):
        year, month, day = map(int, match.groups())
        try:
            parsed = datetime(year, month, day)
        except ValueError:
            continue
        found.append(parsed.strftime("%Y-%m-%d"))
    return found

def fold_keep_punctuation(text: str) -> str:
    value = unicodedata.normalize("NFD", str(text or ""))
    value = "".join(ch for ch in value if unicodedata.category(ch) != "Mn")
    return value.upper()

DATE_LABEL_PRIORITIES = {
    "ASO": [
        ("DATA DA REALIZACAO", 120), ("DATA DE REALIZACAO", 120),
        ("DATA DA REALIZ", 115), ("DATA DE REALIZ", 115),
        ("DATA DO EXAME", 110), ("DATA DE EXAME", 110),
        ("DATA DO ATENDIMENTO", 100), ("DATA DO ATEND", 95),
        ("DATA DA EMISSAO", 85), ("DATA DE EMISSAO", 85), ("EMITIDO EM", 80),
    ],
    "PRONTUARIO": [
        ("DATA DO ATENDIMENTO", 125), ("DATA DE ATENDIMENTO", 125),
        ("DATA DO ATEND", 120), ("DATA DA REALIZACAO", 115),
        ("DATA DE REALIZACAO", 115), ("DATA DA REALIZ", 110), ("DATA DE REALIZ", 110),
        ("DATA DO EXAME", 100), ("DATA DE EXAME", 100),
        ("DATA DA COLETA", 90), ("DATA DE COLETA", 90),
        ("DATA DO LAUDO", 85), ("EMITIDO EM", 75),
    ],
    "AUDIOMETRIA": [
        ("DATA DA REALIZACAO", 135), ("DATA DE REALIZACAO", 135),
        ("DATA DA REALIZ", 130), ("DATA DE REALIZ", 130),
        ("DATA DO ATENDIMENTO", 125), ("DATA DE ATENDIMENTO", 125),
        ("DATA DO ATEND", 120), ("DATA DO EXAME", 115), ("DATA DE EXAME", 115),
        ("DATA DA EMISSAO", 85), ("DATA DE EMISSAO", 85), ("EMITIDO EM", 80),
    ],
    "HEMOGRAMA": [
        ("DATA/HORA COLETA", 145), ("DATA DA COLETA", 140), ("DATA DE COLETA", 140),
        ("DATA DO EXAME", 120), ("DATA DE REALIZACAO", 115),
        ("DATA DA EMISSAO", 85), ("DATA DE EMISSAO", 85), ("EMITIDO EM", 80),
    ],
    "ESPIROMETRIA": [
        ("DATA DO ENSAIO", 145), ("DATA DA VISITA", 140),
        ("PRINT TIME", 125), ("TEST DATE", 125), ("DATE OF TEST", 125),
        ("DATA DA REALIZACAO", 135), ("DATA DE REALIZACAO", 135),
        ("DATA DA REALIZ", 130), ("DATA DE REALIZ", 130),
        ("DATA DO EXAME", 120), ("DATA DE EXAME", 120),
        ("DATA DO ATENDIMENTO", 110), ("DATA DO ATEND", 105),
        ("DATA DO LAUDO", 90), ("DATA DA EMISSAO", 85), ("EMITIDO EM", 80),
    ],
    "TERMO DE ALTERACAO": [
        ("DATA DA ASSINATURA", 140), ("DATA DE ASSINATURA", 140),
        ("DATA E HORA DA ASSINATURA", 140), ("ASSINADO EM", 135), ("ASSINADA EM", 135),
        ("SIGNED ON", 135), ("DATE SIGNED", 135), ("ASSINATURA CONCLUIDA", 130),
        ("CONCLUIDO EM", 125), ("DATA DA EMISSAO", 110), ("DATA DE EMISSAO", 110),
        ("EMITIDO EM", 105), ("DATA DO TERMO", 100),
        ("DATA DA ALTERACAO", 95), ("DATA DE ALTERACAO", 95),
    ],
}

def extract_document_date(doc_type: str, pages_text: list[str]) -> tuple[str, str]:
    """Retorna DD.MM.AAAA a partir de rótulos próprios do documento; fallback: data de recebimento/processamento."""
    labels = DATE_LABEL_PRIORITIES.get(doc_type, DATE_LABEL_PRIORITIES["PRONTUARIO"])
    candidate_scores = Counter()
    candidate_counts = Counter()
    candidate_max_priority = Counter()

    # Datas de nascimento, calibração, admissão etc. não entram: só são consideradas
    # datas imediatamente associadas a rótulos próprios do tipo documental.
    for page_index, page_text in enumerate(pages_text):
        lines = page_text.splitlines()
        for line_index, line in enumerate(lines):
            folded = fold_keep_punctuation(line)
            for label, priority in labels:
                match = re.search(re.escape(label), folded)
                if not match:
                    continue
                tail = line[match.end():]
                dates = parse_date_tokens(tail)
                # Alguns OCRs separam o rótulo e a data em linhas distintas.
                if not dates:
                    for next_line in lines[line_index + 1:line_index + 3]:
                        dates = parse_date_tokens(next_line)
                        if dates:
                            break
                if dates:
                    date_iso = dates[0]
                    # A repetição em cabeçalhos de várias páginas ajuda a reconhecer
                    # a data do mesmo atendimento, sem usar contagem de páginas para classificar.
                    candidate_scores[date_iso] += priority
                    candidate_counts[date_iso] += 1
                    candidate_max_priority[date_iso] = max(candidate_max_priority[date_iso], priority)

            # Em ASOs da Passaúra, a data do documento pode aparecer logo acima
            # do campo "Assinatura do Colaborador", sem rótulo próprio na mesma linha.
            if doc_type == "ASO" and "ASSINATURA DO COLABORADOR" in folded:
                dates = parse_date_tokens(line)
                if not dates:
                    for previous_line in reversed(lines[max(0, line_index - 3):line_index]):
                        dates = parse_date_tokens(previous_line)
                        if dates:
                            break
                if dates:
                    date_iso = dates[0]
                    candidate_scores[date_iso] += 130
                    candidate_counts[date_iso] += 1
                    candidate_max_priority[date_iso] = max(candidate_max_priority[date_iso], 130)

            # Em formulários internos, a data aparece depois da cidade, sem rótulo
            # explícito como "data de emissão": Curitiba, 07 de Janeiro de 2026.
            if doc_type in {"TERMO DE ALTERACAO", "ASO"}:
                folded_line = fold_keep_punctuation(line)
                city_date = re.search(
                    r"^[A-ZÀ-Ý][A-ZÀ-Ý .()/-]{2,},\s*\d{1,2}(?:[./-]\d{1,2}[./-]\d{2,4}|\s+DE\s+[A-ZÇ]+\s+DE\s+\d{4})",
                    folded_line,
                )
                if city_date:
                    dates = parse_date_tokens(line)
                    if dates:
                        date_iso = dates[0]
                        priority = 100 if doc_type == "TERMO DE ALTERACAO" else 90
                        candidate_scores[date_iso] += priority
                        candidate_counts[date_iso] += 1
                        candidate_max_priority[date_iso] = max(candidate_max_priority[date_iso], priority)

    if candidate_scores:
        ranking = sorted(
            candidate_scores,
            key=lambda value: (
                candidate_max_priority[value],
                candidate_counts[value],
                candidate_scores[value],
            ),
            reverse=True,
        )
        if len(ranking) == 1:
            chosen = ranking[0]
        else:
            first, second = ranking[0], ranking[1]
            first_key = (candidate_max_priority[first], candidate_counts[first], candidate_scores[first])
            second_key = (candidate_max_priority[second], candidate_counts[second], candidate_scores[second])
            # Se dois dias têm a mesma força, não escolher uma data arbitrariamente.
            if first_key == second_key:
                chosen = None
            else:
                chosen = first
        if chosen:
            display = datetime.strptime(chosen, "%Y-%m-%d").strftime("%d.%m.%Y")
            return display, "Data identificada no conteúdo do documento"

    received = datetime.now().strftime("%d.%m.%Y")
    return received, "Data de recebimento/processamento (data documental não identificada com segurança)"

def find_aso_page_candidates(pages_text: list[str], selected_cpf: str | None, employee: str) -> list[dict]:
    """Localiza páginas de ASO dentro de um prontuário e valida que pertencem à pessoa identificada.

    Duplicatas do mesmo ASO são agrupadas por pessoa + data e similaridade do conteúdo,
    preservando versões distintas quando o conteúdo realmente muda.
    """
    candidates: list[dict] = []
    seen: dict[tuple[str, str], list[str]] = defaultdict(list)
    selected_cpf_digits = digits_only(selected_cpf or "")
    employee_norm = normalize_text(employee)

    for page_index, page_text in enumerate(pages_text):
        if not page_is_aso(page_text):
            continue

        page_cpfs = extract_labeled_cpfs(page_text) or extract_valid_cpfs(page_text)
        page_name, _ = extract_subject_name("", [page_text])
        page_name_norm = normalize_text(page_name or "")
        name_matches = bool(
            page_name_norm and employee_norm and
            (names_match(page_name_norm, employee_norm) or
             name_tokens_compatible(page_name_norm, employee_norm))
        )

        if selected_cpf_digits and page_cpfs:
            # Se a página tem CPF e ele contradiz o colaborador, nunca oferecer extração.
            if selected_cpf_digits not in page_cpfs:
                continue
            identity_confirmed = True
            identity_key = "CPF:" + selected_cpf_digits
        else:
            # Sem CPF legível na página (ou cadastro por nome), exige nome compatível.
            if not name_matches:
                continue
            identity_confirmed = True
            if selected_cpf_digits:
                identity_key = "CPF:" + selected_cpf_digits
            elif len(page_cpfs) == 1:
                identity_key = "CPF:" + next(iter(page_cpfs))
            else:
                identity_key = "NOME:" + employee_norm

        if not identity_confirmed:
            continue

        date_value, date_source = extract_document_date("ASO", [page_text])
        attendance_type, attendance_source = extract_attendance_type(page_text)
        dedupe_key = (identity_key, date_value)
        normalized_content = normalize_text(page_text)
        duplicate = any(
            SequenceMatcher(None, normalized_content, previous).ratio() >= 0.72
            for previous in seen[dedupe_key]
        )
        if duplicate:
            continue
        seen[dedupe_key].append(normalized_content)
        candidates.append({
            "page_index": page_index,
            "page_number": page_index + 1,
            "date": date_value,
            "date_source": date_source,
            "page_name": page_name or employee,
            "cpf_confirmed": bool(selected_cpf_digits and selected_cpf_digits in page_cpfs),
            "attendance_type": attendance_type,
            "attendance_source": attendance_source,
        })

    return candidates

def make_nonconflicting_dated_path(folder: Path, doc_type: str, employee: str, date_suffix: str) -> Path:
    """Evita sobrescrita e mantém DD.MM.AAAA como último elemento antes de .pdf."""
    base = f"{safe_filename(doc_type)} - {safe_filename(employee)}"
    candidate = folder / f"{base} - {date_suffix}.pdf"
    number = 2
    while candidate.exists():
        candidate = folder / f"{base} - {number:02d} - {date_suffix}.pdf"
        number += 1
    return candidate

def unique_original_name_path(folder: Path, original_name: str) -> Path:
    """Preserva o nome original em pendências; acrescenta número se já existir."""
    folder.mkdir(parents=True, exist_ok=True)
    source_name = Path(original_name).name
    candidate = folder / source_name
    if not candidate.exists():
        return candidate
    stem = Path(source_name).stem
    suffix = Path(source_name).suffix
    number = 2
    while True:
        candidate = folder / f"{stem} - {number:02d}{suffix}"
        if not candidate.exists():
            return candidate
        number += 1

def create_aso_page_copy(source_pdf: Path, destination_folder: Path, employee: str,
                         date_suffix: str, page_index: int) -> Path:
    """Cria e valida um PDF independente com somente a página do ASO, sem alterar o prontuário."""
    if fitz is None:
        raise RuntimeError("PyMuPDF não está disponível para separar a página do ASO.")
    if not source_pdf.exists():
        raise FileNotFoundError(f"Prontuário original não encontrado para extrair o ASO: {source_pdf}")

    destination_folder.mkdir(parents=True, exist_ok=True)
    destination = make_nonconflicting_dated_path(destination_folder, "ASO", employee, date_suffix)
    temp_path = destination_folder / f".{destination.stem}.{uuid.uuid4().hex}.tmp.pdf"
    try:
        with fitz.open(source_pdf) as source_doc:
            if source_doc.is_encrypted:
                raise ValueError("O prontuário está protegido por senha.")
            if page_index < 0 or page_index >= len(source_doc):
                raise IndexError(f"Página {page_index + 1} não existe no prontuário.")
            with fitz.open() as aso_doc:
                aso_doc.insert_pdf(source_doc, from_page=page_index, to_page=page_index)
                aso_doc.set_metadata({
                    "title": f"ASO - {employee}",
                    "subject": "Cópia da página de ASO extraída automaticamente do prontuário",
                    "creator": "Organizador Medicina",
                })
                aso_doc.save(temp_path, garbage=4, deflate=True)

        with fitz.open(temp_path) as check_doc:
            if len(check_doc) != 1:
                raise IOError("A cópia gerada não contém exatamente uma página.")
            # Se houver texto nativo, valida o título. Em PDFs escaneados, a página
            # já foi validada pelo OCR durante a análise e a validação estrutural basta.
            extracted = normalize_text(check_doc[0].get_text("text") or "")
            if extracted and "ATESTADO DE SAUDE OCUPACIONAL" not in extracted and not re.search(r"\bASO\b", extracted):
                raise IOError("A página extraída não passou na validação do título do ASO.")

        if destination.exists():
            destination = make_nonconflicting_dated_path(destination_folder, "ASO", employee, date_suffix)
        os.replace(temp_path, destination)
        if destination.stat().st_size <= 0:
            destination.unlink(missing_ok=True)
            raise IOError("A cópia independente do ASO ficou vazia.")
        return destination
    finally:
        try:
            temp_path.unlink(missing_ok=True)
        except Exception:
            pass

def move_file_verified(source: Path, destination: Path, expected_sha256: str | None = None) -> Path:
    """Move verificável: copia para temporário, valida hash e só então remove a origem."""
    if not source.exists():
        raise FileNotFoundError(f"Arquivo de entrada não encontrado: {source.name}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists():
        raise FileExistsError(f"O destino já existe: {destination.name}")

    original_hash = file_sha256(source)
    if expected_sha256 and original_hash != expected_sha256:
        raise IOError("O arquivo mudou depois da análise; o original foi mantido na Entrada.")
    temp_path = destination.with_name(destination.name + ".organizador_tmp")
    if temp_path.exists():
        temp_path.unlink()
    try:
        shutil.copy2(source, temp_path)
        if file_sha256(temp_path) != original_hash:
            raise IOError("A validação do arquivo copiado falhou; o original foi preservado.")
        # O rename no diretório de destino publica o arquivo completo de uma só vez.
        os.replace(temp_path, destination)
        try:
            source.unlink()
        except Exception as exc:
            raise RuntimeError(
                f"Cópia validada em {destination}, mas não foi possível remover o original: {exc}"
            )
        return destination
    except Exception:
        try:
            if temp_path.exists():
                temp_path.unlink()
        except Exception:
            pass
        raise

def resolve_existing_dossier_folder(cpf: str | None, employee: str, suggested_folder: str) -> tuple[str | None, str]:
    """Reutiliza uma pasta oficial existente quando a identidade da pasta é inequívoca.

    Nunca escolhe uma pasta só por um primeiro nome. Para CPF, compara os nomes completos
   /aliases associados àquele CPF e verifica se a pasta já está vinculada a outro CPF local.
    """
    if DOSSIER_DIR is None or not DOSSIER_DIR.is_dir():
        return None, "Pasta oficial de dossiês indisponível"

    candidate_norms = {normalize_text(suggested_folder), normalize_text(employee)}
    candidate_norms.discard("")
    if cpf:
        try:
            candidate_norms.update(get_alias_names(cpf))
            canonical = get_collaborator(cpf)
            if canonical and canonical[0]:
                candidate_norms.add(normalize_text(canonical[0]))
        except Exception:
            pass

    matches = []
    for folder in DOSSIER_DIR.iterdir():
        if not folder.is_dir():
            continue
        if folder.name.upper() in {"(APP)", "(ENTRADAS DOCUMENTOS)"}:
            continue
        if re.match(r"^\s*[1-4]\s*-", folder.name):
            continue
        if normalize_text(folder.name) in candidate_norms:
            matches.append(folder)

    # Mais de uma pasta com nomes/aliases do mesmo colaborador é situação ambígua.
    unique_paths = {str(p.resolve()).casefold(): p for p in matches}
    matches = list(unique_paths.values())
    if len(matches) > 1:
        return None, "Mais de uma pasta existente corresponde aos nomes do colaborador"
    if not matches:
        return safe_filename(suggested_folder), "Não existe pasta correspondente; será criada após a confirmação"

    existing = matches[0]
    if cpf:
        # Se o banco local já associa essa pasta a outro CPF, não reutilizar.
        try:
            with db_connect() as con:
                owners = con.execute(
                    "SELECT DISTINCT cpf FROM local_people WHERE UPPER(folder_name)=UPPER(?) AND cpf IS NOT NULL",
                    (existing.name,),
                ).fetchall()
            other_cpfs = {r[0] for r in owners if r and r[0] and r[0] != cpf}
            if other_cpfs:
                return None, "A pasta existente já está vinculada a outro CPF"
        except Exception:
            return None, "Não foi possível validar a identidade da pasta existente"

        # Se um nome/alias aparece associado a CPFs diferentes no Benner, não adivinhar
        # qual das pastas com esse nome pertence à pessoa; encaminhar para conferência.
        try:
            possible_cpfs = set()
            for norm in candidate_norms:
                possible_cpfs.update(find_cpf_by_exact_name(norm))
            if possible_cpfs and possible_cpfs != {cpf}:
                return None, "O nome da pasta corresponde a mais de um CPF no cadastro; não é seguro reutilizá-la"
        except Exception:
            pass

    return existing.name, "Pasta existente localizada e validada"

def update_local_folder_name(cpf: str | None, employee: str, folder_name: str):
    """Atualiza o vínculo local para reutilizar a pasta oficial identificada."""
    keys = []
    if cpf:
        keys.append("CPF:" + cpf)
    if employee:
        keys.append("NOME:" + normalize_text(employee))
    with db_connect() as con:
        for key in keys:
            con.execute("UPDATE local_people SET folder_name=? WHERE person_key=?", (folder_name, key))
        con.commit()

def upseg_duplicate_signature(path: Path) -> tuple:
    """Deduplica relatórios idênticos pelo conteúdo textual ou pela imagem renderizada."""
    if fitz is None:
        raise RuntimeError("PyMuPDF não está disponível para conferir duplicidades.")
    with fitz.open(path) as doc:
        if doc.is_encrypted or len(doc) == 0:
            raise ValueError(f"PDF inválido ou protegido: {path.name}")
        pages_text = [page.get_text("text") or "" for page in doc]
        full_text = normalize_text("\n".join(pages_text))
        portal_image_report = _is_radiograph_document_metadata_signal(full_text) and any(
            _page_has_large_radiology_image(page) for page in doc
        )
        # Exportações do portal podem ter exatamente o mesmo texto de cabeçalho,
        # mas radiografias diferentes. Nesses casos a assinatura é visual por página.
        if len(re.sub(r"[^A-Z0-9]", "", full_text)) >= 160 and not portal_image_report:
            return ("TEXT", len(doc), full_text)
        image_hashes = []
        for page in doc:
            pix = page.get_pixmap(matrix=fitz.Matrix(0.45, 0.45), colorspace=fitz.csGRAY, alpha=False)
            image_hashes.append(hashlib.sha256(pix.samples).hexdigest())
        return ("IMAGE", len(doc), tuple(image_hashes))

def _duplicate_signature_digest(path: Path) -> str:
    """Assinatura compacta para deduplicação; o banco guarda somente o hash, não o texto/laudo."""
    signature = upseg_duplicate_signature(path)
    return hashlib.sha256(repr(signature).encode("utf-8", errors="ignore")).hexdigest()

def _name_value_clean(value: str) -> str:
    value = re.split(r"\b(?:CPF|IDENTIDADE|RG|REGISTRO|DATA|IDADE|SEXO|EMPRESA|CARGO|FUNCAO|ATENDIMENTO|ABERTURA)\b", value, flags=re.IGNORECASE)[0]
    value = re.sub(r"[^A-Za-zÀ-ÿ' ]", " ", value)
    value = re.sub(r"\s+", " ", value).strip()
    folded = normalize_text(value)
    generic_starts = (
        "RESULTADO DO EXAME", "RESULTADO DE EXAME", "EXAME DE", "AVALIACAO DE",
        "LAUDO DE", "RELATORIO DE", "FICHA CLINICA", "MEDICINA DO TRABALHO",
        "IRMAOS PASSAURA", "UPSEG", "NOME DO COLABORADOR", "NOME DO FUNCIONARIO",
    )
    if any(folded.startswith(prefix) for prefix in generic_starts):
        return ""
    if len(folded.split()) < 2 or len(folded) < 8:
        return ""
    return value

def _name_near_employee_label(pages_text: list[str]) -> str:
    """Recupera nome em formulários tabulares onde o PDF extrai o valor antes do rótulo."""
    label_re = re.compile(r"\bNOME\s+DO\s+(?:COLABORADOR|FUNCIONARIO)\b|\bNOME\s+DO\s+COLABORADOR\b", re.IGNORECASE)
    blocked = re.compile(r"^(?:EMPRESA|FUNCAO|CARGO|IDADE|SEXO|CPF|DATA|ASSINATURA|RESULTADO|DESCRICAO)\b", re.IGNORECASE)
    for page in pages_text:
        lines = [re.sub(r"\s+", " ", line).strip() for line in (page or "").splitlines()]
        for index, line in enumerate(lines):
            match = label_re.search(line)
            if not match:
                continue
            inline = _name_value_clean(line[match.end():].lstrip(" :-"))
            if inline:
                return inline
            # Primeiro procura após o rótulo; depois antes dele, pois tabelas PDF
            # frequentemente exportam células na ordem visual invertida.
            for offsets in (range(1, 4), range(1, 5)):
                for offset in offsets:
                    candidate_index = index + offset if offsets.start == 1 and offsets.stop == 4 else index - offset
                    if candidate_index < 0 or candidate_index >= len(lines):
                        continue
                    candidate = lines[candidate_index]
                    if not candidate or blocked.search(normalize_text(candidate)):
                        continue
                    cleaned = _name_value_clean(candidate)
                    if cleaned:
                        return cleaned
    return ""

def _content_person_name(pages_text: list[str]) -> str:
    """Obtém o nome exclusivamente do conteúdo, sem recorrer ao nome do PDF."""
    # Rótulo de colaborador tem prioridade sobre títulos em caixa alta que podem
    # ser confundidos com nomes em formulários de acuidade visual e outros laudos.
    labelled = _name_near_employee_label(pages_text)
    if labelled:
        return re.sub(r"\s+", " ", labelled).strip()
    name, reason = extract_subject_name("", pages_text)
    if name and len(normalize_text(name).split()) >= 2 and normalize_text(name) not in {"DO COLABORADOR", "DO FUNCIONARIO"}:
        cleaned = _name_value_clean(name)
        if cleaned:
            return re.sub(r"\s+", " ", cleaned).strip()
    names = extract_person_names("\n".join(pages_text))
    names = {n for n in names if len(n.split()) >= 2 and n not in {"DO COLABORADOR", "DO FUNCIONARIO"}
             and not re.search(r"IRMAOS PASSAURA|UPSEG|MEDICINA DO TRABALHO|RESULTADO DO EXAME|AVALIACAO DE|LAUDO DE", n)}
    if len(names) == 1:
        return next(iter(names))
    return ""

def _content_date(pages_text: list[str], is_aso: bool = False) -> tuple[str, str]:
    """Extrai a data do conteúdo; não usa data codificada no nome do arquivo nem data atual."""
    preferred_type = "ASO" if is_aso else "PRONTUARIO"
    display, source = extract_document_date(preferred_type, pages_text)
    if "Data identificada no conteúdo" in source:
        return display, source

    scores = Counter()
    priorities = (
        (r"DATA\s+DO\s+ATENDIMENTO|DATA\s+DE\s+ATENDIMENTO", 140),
        (r"DATA\s+DO\s+EXAME|DATA\s+DE\s+EXAME|DATA\s+DA\s+REALIZACAO|DATA\s+DE\s+REALIZACAO", 130),
        (r"DATA\s+DA\s+COLETA|DATA\s+DE\s+COLETA", 120),
        (r"DATA\s+FICHA|DATA\s+DO\s+ATEND", 115),
    )
    for page in pages_text:
        lines = page.splitlines()
        for index, line in enumerate(lines):
            folded = fold_keep_punctuation(line)
            if any(term in folded for term in ("NASCIMENTO", "CALIBRACAO", "REVISAO", "IMPRESSAO", "VENCIMENTO")):
                continue
            for pattern, priority in priorities:
                if re.search(pattern, folded):
                    candidate_text = line
                    if not parse_date_tokens(candidate_text):
                        candidate_text += " " + " ".join(lines[index + 1:index + 3])
                    for date_iso in parse_date_tokens(candidate_text):
                        scores[date_iso] += priority
            # Alguns relatórios da clínica assinam a data como "Curitiba, 08 de janeiro de 2026".
            if re.search(r"\b(?:CURITIBA|SAO PAULO|COLOMBO)\b", folded):
                for date_iso in parse_date_tokens(line):
                    scores[date_iso] += 75
    if not scores:
        return "", "Data documental não identificada no conteúdo"
    ranked = sorted(scores.items(), key=lambda pair: (pair[1], pair[0]), reverse=True)
    if len(ranked) > 1 and ranked[0][1] == ranked[1][1]:
        return "", "Mais de uma data documental possível no conteúdo"
    date_iso = ranked[0][0]
    return datetime.strptime(date_iso, "%Y-%m-%d").strftime("%d.%m.%Y"), "Data identificada por OCR/texto do conteúdo"

def _content_birth_date(pages_text: list[str]) -> str:
    """Extrai somente a data explicitamente rotulada como nascimento (DD.MM.AAAA)."""
    for page in pages_text:
        lines = page.splitlines()
        for index, line in enumerate(lines):
            folded = normalize_text(line)
            if "DATA DE NASCIMENTO" not in folded and not re.search(r"\bNASCIMENTO\b", folded):
                continue
            dates = parse_date_tokens(line)
            if not dates:
                for next_line in lines[index + 1:index + 3]:
                    dates = parse_date_tokens(next_line)
                    if dates:
                        break
            if dates:
                return datetime.strptime(dates[0], "%Y-%m-%d").strftime("%d.%m.%Y")
    return ""


def _signed_date_difference_days(document_date: str, aso_date: str) -> int | None:
    """Retorna diferença em dias (laudo - ASO); None quando uma das datas não é válida."""
    document_tokens = parse_date_tokens(document_date or "")
    aso_tokens = parse_date_tokens(aso_date or "")
    if not document_tokens or not aso_tokens:
        return None
    try:
        document_day = datetime.strptime(document_tokens[0], "%Y-%m-%d").date()
        aso_day = datetime.strptime(aso_tokens[0], "%Y-%m-%d").date()
    except ValueError:
        return None
    return (document_day - aso_day).days


def _content_has_person(text: str, employee_name: str) -> bool:
    """Confirma o nome no próprio texto quando o layout tabular impede extrair o campo."""
    folded = normalize_text(text)
    tokens = [t for t in normalize_text(employee_name).split() if len(t) > 1 and t not in {"DE", "DA", "DO", "DOS", "DAS", "E"}]
    return len(tokens) >= 2 and all(re.search(r"(?<![A-Z0-9])" + re.escape(token) + r"(?![A-Z0-9])", folded) for token in tokens)

def _content_is_internal_passaura_clinical_form(text: str) -> bool:
    """Reconhece a Ficha Clínica interna da Passaúra mesmo quando a logo está cortada.

    A associação continua dependendo da identidade, data e atendimento compatíveis
    com o ASO. Esta função só acrescenta um sinal estrutural específico do formulário;
    ela não libera documentos genéricos que contenham apenas uma palavra isolada.
    """
    folded = normalize_text(text)

    # Os dois cabeçalhos são característicos deste modelo de ficha.
    required_headers = (
        "ESTILO DE VIDA E ANTECEDENTES",
        "PREENCHIMENTO DO MEDICO",
    )
    if not all(header in folded for header in required_headers):
        return False

    # Confirmações independentes do layout. Exigimos pelo menos três para reduzir
    # o risco de classificar outro formulário médico como a ficha da Passaúra.
    supporting_signals = (
        r"\bOBSERVACOES MEDICAS\b",
        r"\bASSINATURA FUNCIONARIO\b",
        r"\bPRESSAO ARTERIAL\b",
        r"\bPESO\b",
        r"\bSETOR\b",
        r"\bFUNCAO\b",
        r"\bIDADE\b",
    )
    confirmations = sum(bool(re.search(pattern, folded)) for pattern in supporting_signals)
    return confirmations >= 3

def _content_is_clinic_document(text: str) -> bool:
    """Sinaliza laudos da clínica ou a Ficha Clínica interna reconhecida pela estrutura."""
    folded = normalize_text(text)
    has_clinic_brand = (
        "UPSEG" in folded
        or "GRUPOUPSEG" in folded
        or "IRMAOS PASSAURA" in folded
    )
    return has_clinic_brand or _content_is_internal_passaura_clinical_form(folded)

CHECKLIST_EXAM_LABELS = {
    "ACIDO_HIPURICO": "Ácido hipúrico",
    "ACIDO_METILHIPURICO": "Ácido metilhipúrico",
    "AUDIOMETRIA": "Audiometria",
    "ACUIDADE_VISUAL": "Acuidade visual",
    "ESPIROMETRIA": "Espirometria",
    "ELETROCARDIOGRAMA": "Eletrocardiograma (ECG)",
    "ELETROENCEFALOGRAMA": "Eletroencefalograma (EEG)",
    "PSICOSSOCIAL": "Avaliação psicológica/psicossocial",
    "EXAME_CLINICO": "Exame clínico / ficha clínica",
    "EQUILIBRIO_ROMBERG": "Teste de Romberg / equilíbrio",
    "HEMOGRAMA": "Hemograma completo",
    "GAMA_GT": "Gama GT",
    "GLICEMIA": "Glicemia / glicose",
    "TGO": "TGO",
    "TGP": "TGP",
    "CADMIO": "Cádmio",
    "CHUMBO": "Chumbo",
    "CROMO": "Cromo",
    "MANGANES": "Manganês",
    "TIPAGEM_SANGUINEA": "Tipagem sanguínea",
    "EXAME_TOXICOLOGICO": "Exame toxicológico",
    "URINA_ACETONA": "Urina (acetona)",
    "RX_TORAX_OIT": "Raio X do tórax PA-OIT",
    "RX_COLUNA_CERVICAL": "Raio X da coluna cervical",
    "RX_COLUNA_LOMBO_SACRA": "Raio X da coluna lombossacra",
    "RX_QUADRIL": "Raio X do quadril / bacia",
    "RADIOGRAFIA": "Radiografia (região não especificada)",
}

CHECKLIST_EXAM_PATTERNS = {
    "ACIDO_METILHIPURICO": r"ACIDO\s+METIL\s*HIPURICO",
    "ACIDO_HIPURICO": r"ACIDO\s+HIPURICO",
    "AUDIOMETRIA": r"AUDIOMETR",
    "ACUIDADE_VISUAL": r"ACUIDADE\s+VISUAL|TESTE\s+DE\s+VISAO",
    "ESPIROMETRIA": r"ESPIROMETRIA|TESTE\s+DE\s+FUNCAO\s+PULMONAR|FUNCAO\s+PULMONAR",
    "ELETROCARDIOGRAMA": r"ELETROCARDIOGRAMA|\bECG\b",
    "ELETROENCEFALOGRAMA": r"ELETROENCEFALOGRAMA|\bEEG\b",
    "PSICOSSOCIAL": r"AVAL\s+PSICOLOGICA|AVALIACAO\s+PSICOLOGICA|AVALIACAO\s+PSICOSSOCIAL|PSICOSSOCIAL",
    "EXAME_CLINICO": r"EXAME\s+CLINICO|AVALIACAO\s+CLINICA|ANAMNESE\s+CLINICA",
    "EQUILIBRIO_ROMBERG": r"ROMBERG|AVALIACAO\s+DO\s+EQUILIBRIO|TESTE\s+DE\s+EQUILIBRIO",
    "HEMOGRAMA": r"HEMOGRAMA(?:\s+COMPLETO)?",
    "GAMA_GT": r"GAMA\s*GT|GAMA\s+GLUTAMIL(?:\s+TRANSFERASE|TRANSFERASE)",
    "GLICEMIA": r"GLICEMIA|GLICOSE(?:\s+JEJUM)?",
    "TGO": r"\bTGO\b|TRANSAMINASE\s+OXALACETICA",
    "TGP": r"\bTGP\b|TRANSAMINASE\s+PIRUVICA",
    "CADMIO": r"CADMIO",
    "CHUMBO": r"CHUMBO",
    "CROMO": r"CROMO",
    "MANGANES": r"MANGANES",
    "TIPAGEM_SANGUINEA": r"TIPAGEM\s+SANGUINEA|GRUPO\s+SANGUINEO|FATOR\s+RH",
    "EXAME_TOXICOLOGICO": r"TOXICOLOGICO|TOXICOLOGIA",
    "URINA_ACETONA": r"URINA.{0,40}ACETONA|ACETONA.{0,40}(?:URINA|URINARIA)",
    "RX_TORAX_OIT": r"(?:RA[I1L]O\s*X|RX|RADIOGRAFIA).{0,45}TORAX(?:.{0,25}(?:OIT|PA))?|FOLHA\s+DE\s+LEITURA\s+RADIOLOGICA.{0,80}PNEUMOCONIOSE",
    "RX_COLUNA_CERVICAL": r"(?:RA[I1L]O\s*X|RX|RADIOGRAFIA).{0,45}COLUNA\s+CERVICAL|RX\s+DIGITAL\s+DA\s+COLUNA\s+CERVICAL",
    "RX_COLUNA_LOMBO_SACRA": r"(?:RA[I1L]?O\s*X|RX|RADIOGRAFIA).{0,55}(?:COLUNA\s+)?LOMBO\s+SACR?A|RX\s+DIGITAL\s+DA\s+COLUNA\s+LOMBO\s+SACR?A",
    "RX_QUADRIL": r"(?:RA[I1L]O\s*X|RX|RADIOGRAFIA).{0,40}QUADRIL|RADIOGRAFIA\s+DIGITAL\s+DA\s+BACIA",
    "RADIOGRAFIA": r"RADIOGRAFIA|RA[I1L]?O\s*X|\bRX\b",
}

CHECKLIST_RX_KEYS = {
    "RX_TORAX_OIT", "RX_COLUNA_CERVICAL", "RX_COLUNA_LOMBO_SACRA", "RX_QUADRIL", "RADIOGRAFIA"
}

CHECKED_BOX_RE = re.compile(
    r"\(\s*([Xx]|✓|✔|☒|☑)?\s*\)|\[\s*([Xx]|✓|✔|☒|☑)?\s*\]|([☒☑])"
)

def _detect_checklist_exam_keys(text: str) -> set[str]:
    """Detecta exames documentados no conteúdo, usando nomes e sinônimos clínicos."""
    folded = normalize_text(text or "")
    keys = {key for key, pattern in CHECKLIST_EXAM_PATTERNS.items() if re.search(pattern, folded)}
    # Se o texto indicar uma região específica, ela substitui a categoria genérica.
    if keys & (CHECKLIST_RX_KEYS - {"RADIOGRAFIA"}):
        keys.discard("RADIOGRAFIA")
    return keys

def _clean_unmapped_exam_label(value: str) -> str:
    value = re.sub(r"\b\d{1,2}/\d{1,2}/\d{2,4}\b.*$", "", value or "")
    value = re.sub(r"\(\s*\d+\s*MESES?\s*\)", "", value, flags=re.I)
    value = re.sub(r"^\s*[-:;,.]+|[-:;,.]+\s*$", "", value)
    value = re.sub(r"\s+", " ", value).strip()
    return value[:90]

def extract_aso_requested_exam_details(text: str) -> dict:
    """Lê a seção de exames do ASO e considera apenas opções marcadas.

    Se OCR/texto não permitir ler as marcações, retorna estado inconclusivo em vez
    de afirmar que todos os exames estão faltando.
    """
    raw = str(text or "")
    lines = raw.splitlines()
    start_index = None
    for index, line in enumerate(lines):
        folded = normalize_text(line)
        if "REALIZOU OS SEGUINTES EXAMES COMPLEMENTARES" in folded:
            start_index = index
            break
    if start_index is None:
        for index, line in enumerate(lines):
            folded = normalize_text(line)
            if "EXAMES COMPLEMENTARES" in folded:
                start_index = index
                break
    if start_index is None:
        return {"available": False, "reliable": False, "state": "sem_lista", "keys": set(),
                "unmapped": [], "labels": [], "reason": "Lista de exames complementares não localizada no ASO."}

    section_lines = []
    heading_line = lines[start_index]
    heading_match = re.search(r"REALIZOU\s+OS\s+SEGUINTES\s+EXAMES\s+COMPLEMENTARES|EXAMES\s+COMPLEMENTARES", heading_line, re.I)
    if heading_match and heading_match.end() < len(heading_line):
        section_lines.append(heading_line[heading_match.end():])
    for line in lines[start_index + 1:start_index + 100]:
        folded = normalize_text(line)
        if re.match(r"^5\s*[-.)]?\s*CONCLUSAO", folded) or re.match(r"^CONCLUSAO\s+(?:APTO|INAPTO)", folded):
            break
        section_lines.append(line)
    section = "\n".join(section_lines)
    tokens = list(CHECKED_BOX_RE.finditer(section))
    keys: set[str] = set()
    unmapped: list[str] = []
    checked_count = 0
    unchecked_count = 0

    if tokens:
        for token_index, token in enumerate(tokens):
            mark = (token.group(1) or token.group(2) or token.group(3) or "").strip()
            end = tokens[token_index + 1].start() if token_index + 1 < len(tokens) else len(section)
            entry = section[token.end():end]
            if mark:
                checked_count += 1
                found = _detect_checklist_exam_keys(entry)
                if found:
                    keys.update(found)
                else:
                    label = _clean_unmapped_exam_label(entry)
                    if label and label not in unmapped:
                        unmapped.append(label)
            else:
                unchecked_count += 1
        if checked_count == 0 and unchecked_count:
            state = "nenhum_marcado"
            reliable = True
            reason = "A seção foi localizada, mas nenhuma caixa de exame foi identificada como marcada."
        else:
            state = "lido"
            reliable = checked_count > 0
            reason = "Exames extraídos das opções marcadas no ASO."
    else:
        # Fallback apenas informativo: reconhece nomes, mas não presume que estejam marcados.
        keys = _detect_checklist_exam_keys(section)
        state = "marcacao_nao_lida" if keys else "lista_sem_marcacoes"
        reliable = False
        reason = "Os nomes dos exames aparecem, mas o OCR não permitiu confirmar quais caixas estão marcadas."
        for line in section_lines:
            if _detect_checklist_exam_keys(line):
                continue
            label = _clean_unmapped_exam_label(line)
            if label and any(ch.isalpha() for ch in label) and len(label) > 5 and label not in unmapped:
                # Limita linhas genéricas para não transformar datas/rodapés em exames.
                if re.search(r"EXAME|AVAL|RAIO|RX|ACIDO|HEMOGRAMA|AUDIOMET|ESPIRO|TGO|TGP", normalize_text(label)):
                    unmapped.append(label)

    labels = [CHECKLIST_EXAM_LABELS.get(key, key.replace("_", " ")) for key in sorted(keys)]
    return {"available": True, "reliable": reliable, "state": state, "keys": keys,
            "unmapped": unmapped, "labels": labels, "reason": reason,
            "checked_count": checked_count, "unchecked_count": unchecked_count}

def extract_aso_requested_exam_keys(text: str) -> set[str]:
    """Compatibilidade: retorna somente exames marcados, não meras menções do ASO."""
    return set(extract_aso_requested_exam_details(text).get("keys", set()))

def compare_aso_exam_checklist(request_details: dict, documents: list[dict]) -> dict:
    """Compara os exames marcados no ASO com o conteúdo dos documentos associados."""
    if not request_details.get("available"):
        return {"state": "sem_lista", "requested": [], "found": [], "missing": [], "uncertain": [],
                "summary": request_details.get("reason", "Lista de exames não localizada no ASO.")}
    if not request_details.get("reliable"):
        return {"state": "inconclusivo", "requested": request_details.get("labels", []), "found": [],
                "missing": [], "uncertain": request_details.get("unmapped", []),
                "summary": request_details.get("reason", "Não foi possível ler as marcações do ASO.")}
    if request_details.get("state") == "nenhum_marcado":
        return {"state": "nenhum_marcado", "requested": [], "found": [], "missing": [], "uncertain": [],
                "summary": request_details.get("reason", "Nenhum exame marcado no ASO.")}

    requested = set(request_details.get("keys", set()))
    found: set[str] = set()
    visual_radiographs = 0
    for doc in documents:
        found.update(_detect_checklist_exam_keys(doc.get("full", "")))
        if doc.get("_from_pending_index"):
            found.update(set(doc.get("checklist_exam_keys", set())))
            # Documentos da pasta de pendências podem vir do índice compacto salvo;
            # reutiliza as categorias já extraídas sem guardar o texto médico integral.
            found.update(set(doc.get("exam_keys", set())) - {"RADIOGRAFIA_VISUAL_CANDIDATA"})
        if doc.get("clinical_form") or any(page_is_clinical_form(p) for p in doc.get("analysis_pages", [])):
            found.add("EXAME_CLINICO")
        if doc.get("visual_radiography_candidate"):
            visual_radiographs += 1

    specific_rx = requested & (CHECKLIST_RX_KEYS - {"RADIOGRAFIA"})
    found_specific_rx = found & (CHECKLIST_RX_KEYS - {"RADIOGRAFIA"})
    uncertain = []

    # Radiografias exportadas como imagem podem não trazer o nome da região no texto.
    if visual_radiographs:
        if len(specific_rx) == 1 and not found_specific_rx:
            # Só associa automaticamente quando o ASO pede uma única região radiográfica.
            found.update(specific_rx)
        elif len(specific_rx) > 1:
            # Não gerar alerta redundante quando os laudos textuais já confirmaram
            # todas as regiões solicitadas no ASO. As imagens continuam no prontuário;
            # apenas não acrescentam uma dúvida que já foi resolvida por outro laudo.
            unconfirmed_specific_rx = specific_rx - found_specific_rx
            if unconfirmed_specific_rx:
                uncertain.append(
                    f"{visual_radiographs} radiografia(s) em imagem sem região identificável; "
                    f"{len(unconfirmed_specific_rx)} região(ões) solicitada(s) ainda dependem de confirmação."
                )
        elif "RADIOGRAFIA" in requested:
            found.add("RADIOGRAFIA")

    if "RADIOGRAFIA" in requested and (found_specific_rx or visual_radiographs):
        found.add("RADIOGRAFIA")

    missing_keys = requested - found
    if visual_radiographs and len(specific_rx) > 1:
        # A imagem foi associada por identidade/data, mas não contém texto que permita
        # determinar a região. Não chamar esses subtipos de ausentes sem essa distinção.
        missing_keys.difference_update(specific_rx - found_specific_rx)
    # Uma radiografia genérica no arquivo não confirma um subtipo específico do ASO.
    if specific_rx and "RADIOGRAFIA" in found and not found_specific_rx:
        for key in sorted(specific_rx):
            label = CHECKLIST_EXAM_LABELS.get(key, key)
            uncertain.append(f"{label}: há referência a radiografia, mas a região não foi identificada.")
            missing_keys.discard(key)

    requested_labels = [CHECKLIST_EXAM_LABELS.get(k, k.replace("_", " ")) for k in sorted(requested)]
    found_relevant = requested & found
    found_labels = [CHECKLIST_EXAM_LABELS.get(k, k.replace("_", " ")) for k in sorted(found_relevant)]
    missing_labels = [CHECKLIST_EXAM_LABELS.get(k, k.replace("_", " ")) for k in sorted(missing_keys)]
    unmapped = request_details.get("unmapped", [])
    uncertain.extend([f"Exame marcado sem categoria reconhecida: {v}" for v in unmapped])

    if missing_labels:
        state = "faltando"
        summary = "Exame(s) marcado(s) no ASO não localizado(s) nos PDFs associados."
    elif uncertain:
        state = "inconclusivo"
        summary = "Há exame(s) cuja correspondência não pôde ser confirmada com segurança."
    else:
        state = "completo"
        summary = "Todos os exames marcados no ASO foram localizados nos PDFs associados."
    return {"state": state, "requested": requested_labels, "found": found_labels,
            "missing": missing_labels, "uncertain": uncertain, "summary": summary}

def _is_portal_exam_metadata_signal(text: str) -> bool:
    """Reconhece a exportação tradicional do portal Mais Laudo.

    Mantida separada para decidir quando vale executar OCR complementar em páginas
    com texto nativo. O reconhecimento de imagem radiográfica também aceita o modelo
    de cabeçalho sem marca do portal, mas não força OCR em toda imagem grande.
    """
    folded = normalize_text(text or "")
    has_name = bool(re.search(r"\bNOME\s*:?\s*[A-ZÀ-Ý][A-ZÀ-Ý ']{4,}", folded))
    return (
        has_name
        and "DATA DE NASCIMENTO" in folded
        and "DATA DO EXAME" in folded
        and ("MAISLAUDO" in folded or "MAIS TELEMEDICINA" in folded)
    )

def _is_radiograph_document_metadata_signal(text: str) -> bool:
    """Reconhece cabeçalho de exame com paciente, nascimento, sexo e data do exame.

    O sinal genérico substitui a dependência de uma marca de portal. A confirmação
    final ainda exige imagens grandes em todas as páginas e associação com ASO do
    mesmo colaborador/data que solicite radiografia.
    """
    folded = normalize_text(text or "")
    has_name = bool(re.search(r"\bNOME\s*:?\s*[A-ZÀ-Ý][A-ZÀ-Ý ']{4,}", folded))
    has_birth_date = bool(re.search(r"\bDATA\s+DE\s+NASCIMENTO\b", folded))
    has_sex = bool(re.search(r"\bSEXO\s+(?:MASCULINO|FEMININO|M|F)\b", folded))
    has_exam_date = bool(re.search(r"\bDATA\s+DO\s+EXAME\b", folded))
    return (
        _is_portal_exam_metadata_signal(folded)
        or (has_name and has_birth_date and has_sex and has_exam_date)
    )

def _page_has_large_radiology_image(page) -> bool:
    """Aceita imagens radiológicas retrato ou paisagem, sem exigir proporção quadrada."""
    page_area = max(1.0, float(page.rect.width * page.rect.height))
    for image in page.get_images(full=True):
        xref, width, height = image[0], image[2], image[3]
        # Alguns PDFs da UPSEG exportam a radiografia em paisagem (ex.: 900x640).
        # O limite anterior exigia pelo menos 650 px em ambos os lados e descartava
        # esse formato válido. Mantemos resolução mínima e confirmação por área da
        # página, proporção e metadados de identidade/data antes de associar.
        long_side = max(width, height)
        short_side = min(width, height)
        if long_side < 800 or short_side < 500:
            continue
        for rect in page.get_image_rects(xref):
            area_ratio = (rect.width * rect.height) / page_area
            image_ratio = rect.width / max(1.0, rect.height)
            # Radiografias do portal chegam em páginas verticais; outras projeções
            # podem ser horizontais. O tamanho/área da imagem são mais importantes.
            if area_ratio >= 0.25 and 0.32 <= image_ratio <= 2.80:
                return True
    return False

def _is_portal_radiograph_image_pdf(path: Path, pages_text: list[str]) -> bool:
    """Detecta PDFs de exame com cabeçalho do paciente e imagens radiográficas.

    Aceita tanto a exportação tradicional do Mais Laudo quanto PDFs que trazem
    apenas Nome, Data de Nascimento, Sexo e Data do exame. É apenas um candidato
    visual: a classificação como RADIOGRAFIA só é confirmada quando o ASO da mesma
    pessoa/data solicita Raio X/Radiografia. O nome/código do arquivo nunca participa.
    """
    if fitz is None or not 1 <= len(pages_text) <= 6:
        return False
    folded = normalize_text("\n".join(pages_text))
    if not _is_radiograph_document_metadata_signal(folded):
        return False
    try:
        with fitz.open(path) as doc:
            if doc.is_encrypted or not 1 <= len(doc) <= 6:
                return False
            # Em exportações radiográficas, cada página contém uma projeção.
            # Exigir imagem grande em todas as páginas evita classificar anexos mistos.
            return all(_page_has_large_radiology_image(page) for page in doc)
    except Exception:
        return False

OCR_CHECKPOINT_SCHEMA = 1


def _ocr_checkpoint_path(path: Path, checkpoint_dir: Path | str, force_ocr: bool = False) -> tuple[Path, str]:
    source_sha = file_sha256(Path(path))
    mode = f"{_ocr_profile}_{'force' if force_ocr else 'base'}"
    target_dir = Path(checkpoint_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(target_dir, 0o700)
    except OSError:
        pass
    return target_dir / f"{source_sha}_{mode}.json", source_sha


def _load_ocr_checkpoint(path: Path, checkpoint_dir: Path | str | None,
                         force_ocr: bool = False) -> tuple[list[str], str] | None:
    """Carrega texto OCR finalizado de um PDF; nunca aceita cache de outro conteúdo."""
    if checkpoint_dir is None:
        return None
    cache_path, source_sha = _ocr_checkpoint_path(path, checkpoint_dir, force_ocr)
    try:
        with cache_path.open("r", encoding="utf-8") as handle:
            payload = json.load(handle)
        if (
            payload.get("schema") != OCR_CHECKPOINT_SCHEMA
            or payload.get("source_sha256") != source_sha
            or payload.get("mode") != f"{_ocr_profile}_{'force' if force_ocr else 'base'}"
            or payload.get("profile") != _ocr_profile
            or not isinstance(payload.get("pages"), list)
            or not all(isinstance(page, str) for page in payload["pages"])
            or not payload.get("pages")
            or not isinstance(payload.get("method"), str)
        ):
            return None
        return payload["pages"], payload["method"]
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        return None


def _save_ocr_checkpoint(path: Path, checkpoint_dir: Path | str | None,
                         pages: list[str], method: str, force_ocr: bool = False) -> bool:
    """Grava um checkpoint atômico após concluir a leitura de um PDF."""
    if checkpoint_dir is None or not pages:
        return False
    cache_path, source_sha = _ocr_checkpoint_path(path, checkpoint_dir, force_ocr)
    temp_path = cache_path.with_name(cache_path.name + f".{uuid.uuid4().hex}.tmp")
    payload = {
        "schema": OCR_CHECKPOINT_SCHEMA,
        "source_sha256": source_sha,
        "mode": f"{_ocr_profile}_{'force' if force_ocr else 'base'}",
        "profile": _ocr_profile,
        "pages": pages,
        "method": method,
    }
    try:
        with temp_path.open("w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, separators=(",", ":"))
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.chmod(temp_path, 0o600)
        except OSError:
            pass
        os.replace(temp_path, cache_path)
        return True
    except OSError:
        try:
            temp_path.unlink(missing_ok=True)
        except OSError:
            pass
        # A indisponibilidade do cache não deve impedir o processamento normal.
        return False


def _cached_pdf_read(path: Path, content_cache: dict, progress_callback=None,
                     file_index=1, file_total=1,
                     checkpoint_dir: Path | str | None = None):
    key = str(path)
    if key in content_cache:
        cached = content_cache[key]
        if isinstance(cached, Exception):
            raise cached
        return cached

    cached_pages = _load_ocr_checkpoint(path, checkpoint_dir, force_ocr=False)
    if cached_pages is not None:
        content_cache[key] = cached_pages
        if progress_callback:
            progress_callback(
                0.18 * file_index / max(1, file_total),
                f"Checkpoint OCR reutilizado {file_index}/{file_total} — {path.name}",
            )
        return cached_pages

    pages, method = extract_pdf_pages(path, progress_callback=progress_callback,
                                      file_index=file_index, file_total=file_total)
    _save_ocr_checkpoint(path, checkpoint_dir, pages, method, force_ocr=False)
    content_cache[key] = (pages, method)
    return pages, method

def _within_aso_exam_date_window(document_date: str, aso_date: str,
                                max_days: int = ASO_EXAM_DATE_WINDOW_DAYS) -> bool:
    """True quando a data do exame fica até N dias antes/depois da data do ASO."""
    delta = _signed_date_difference_days(document_date, aso_date)
    return delta is not None and abs(delta) <= max_days


def _deduplicate_aso_anchors(anchors: list[dict]) -> list[dict]:
    """Colapsa ASOs byte-a-byte idênticos antes da associação dos exames.

    As cópias extras permanecem como fontes do pacote, mas deixam de competir
    como atendimentos/âncoras independentes.
    """
    unique = []
    by_digest = {}
    for raw_anchor in anchors:
        anchor = dict(raw_anchor)
        digest = file_sha256(Path(anchor["path"]))
        if digest in by_digest:
            by_digest[digest].setdefault("duplicate_aso_paths", []).append(Path(anchor["path"]))
            continue
        anchor["duplicate_aso_paths"] = []
        anchor["aso_content_sha256"] = digest
        by_digest[digest] = anchor
        unique.append(anchor)
    return unique


def build_upseg_groups(files: list[Path], known_cpfs: set[str], progress_callback=None,
                       preloaded_document_info: dict | None = None, anchor_paths: set[str] | None = None,
                       complement_mode: bool = False,
                       checkpoint_dir: Path | str | None = None):
    """Agrupa pacotes clínicos usando OCR/texto do documento: identidade, data e atendimento.

    Os nomes dos arquivos e seus códigos nunca participam da classificação ou associação.
    """
    content_cache = {}
    document_info = {}
    preloaded_document_info = preloaded_document_info or {}
    anchor_paths = {str(Path(v)) for v in anchor_paths} if anchor_paths is not None else None
    total_files = max(1, len(files))

    # Primeira passagem: ler o conteúdo de todos os PDFs. Páginas digitalizadas passam
    # pelo OCR normal; documentos com sinais de UPSEG/ASO recebem OCR complementar,
    # mesmo quando também possuem camada de texto, para recuperar campos manuscritos.
    for index, path in enumerate(files, start=1):
        try:
            cached_info = preloaded_document_info.get(str(path))
            if cached_info is not None:
                # Índice persistente da pasta de pendências: evita reabrir PDF/OCR.
                # O texto integral não é armazenado; a associação usa campos estruturados.
                info = dict(cached_info)
                info["path"] = path
                document_info[str(path)] = info
                if progress_callback:
                    progress_callback(0.18 * index / total_files,
                                      f"Usando índice salvo {index}/{total_files} — {path.name}")
                continue

            pages, method = _cached_pdf_read(
                path, content_cache, progress_callback, index, total_files,
                checkpoint_dir=checkpoint_dir,
            )
            full = "\n".join(pages)
            preliminary_aso = any(page_is_aso(page) for page in pages)
            clinic_signal = _content_is_clinic_document(full)
            portal_exam_signal = _is_portal_exam_metadata_signal(full)
            if clinic_signal or preliminary_aso or portal_exam_signal:
                # Mantém a leitura complementar para recuperar campos manuscritos,
                # mas salva o resultado final por PDF para não repetir OCR em uma retomada.
                forced_pages = _load_ocr_checkpoint(path, checkpoint_dir, force_ocr=True)
                if forced_pages is not None:
                    pages, method = forced_pages
                    if progress_callback:
                        progress_callback(
                            0.18 * index / max(1, total_files),
                            f"Checkpoint OCR complementar reutilizado {index}/{total_files} — {path.name}",
                        )
                else:
                    pages, method = extract_pdf_pages(path, progress_callback=progress_callback,
                                                       file_index=index, file_total=total_files, force_ocr=True,
                                                       previous_pages=pages)
                    _save_ocr_checkpoint(path, checkpoint_dir, pages, method, force_ocr=True)
                content_cache[str(path)] = (pages, method)
                full = "\n".join(pages)
            analysis_pages = pages_for_document_analysis(pages)
            doc_type, class_reason, exam_keys, aso_count, clinical_form = classify_pages("", analysis_pages)
            is_aso = any(page_is_aso(page) for page in pages)
            visual_radiography_candidate = (
                not exam_keys and not clinical_form
                and _is_portal_radiograph_image_pdf(path, analysis_pages)
            )
            if visual_radiography_candidate:
                exam_keys = set(exam_keys)
                exam_keys.add("RADIOGRAFIA_VISUAL_CANDIDATA")
            requested_exam_details = extract_aso_requested_exam_details(full) if is_aso else {
                "available": False, "reliable": False, "state": "sem_lista", "keys": set(), "labels": [], "unmapped": [],
                "reason": "Documento sem ASO independente."}
            requested_exam_keys = set(requested_exam_details.get("keys", set()))
            checklist_exam_keys = _detect_checklist_exam_keys(full)
            if clinical_form:
                checklist_exam_keys.add("EXAME_CLINICO")
            subject_name = _content_person_name(analysis_pages)
            labeled_cpfs = extract_labeled_cpfs(full)
            cpf, cpf_candidates, cpf_reason = select_employee_cpf(analysis_pages, known_cpfs)
            if len(labeled_cpfs) == 1:
                cpf = next(iter(labeled_cpfs))
            elif len(labeled_cpfs) > 1:
                cpf = None
            date_display, date_reason = _content_date(analysis_pages, is_aso=is_aso)
            birth_date = _content_birth_date(analysis_pages)
            attendance_type, attendance_source = extract_attendance_type("\n".join(analysis_pages))
            document_info[str(path)] = {
                "path": path, "pages": pages, "method": method, "full": full,
                "analysis_pages": analysis_pages, "doc_type": doc_type,
                "class_reason": class_reason, "exam_keys": exam_keys,
                "is_aso": is_aso, "aso_count": aso_count, "clinical_form": bool(clinical_form),
                "name": subject_name, "cpfs": labeled_cpfs, "cpf": cpf,
                "cpf_candidates": cpf_candidates, "cpf_reason": cpf_reason,
                "date": date_display, "date_reason": date_reason,
                "birth_date": birth_date,
                "attendance_type": attendance_type, "attendance_source": attendance_source,
                "clinic_signal": _content_is_clinic_document(full),
                "upseg_brand_signal": "UPSEG" in normalize_text(full),
                "visual_radiography_candidate": visual_radiography_candidate,
                "requested_exam_keys": requested_exam_keys,
                "requested_exam_details": requested_exam_details,
                "checklist_exam_keys": checklist_exam_keys,
            }
        except Exception as exc:
            content_cache[str(path)] = exc
            document_info[str(path)] = {"path": path, "error": str(exc)}
        if progress_callback:
            progress_callback(0.18 * index / total_files,
                              f"Leitura do conteúdo/OCR {index}/{total_files} — {path.name}")

    # ASO separado é o documento âncora: dele saem CPF, nome, data e tipo de atendimento.
    aso_anchors = []
    for info in document_info.values():
        if info.get("error") or not info.get("is_aso"):
            continue
        if anchor_paths is not None and str(info.get("path")) not in anchor_paths:
            continue
        # Um PDF comum que já contém ASO + vários laudos continua no fluxo tradicional.
        if info.get("exam_keys") or info.get("clinical_form"):
            continue
        name = info.get("name", "")
        cpf = info.get("cpf") or ""
        if not cpf and name:
            by_name = find_cpf_by_exact_name(name)
            if len(by_name) == 1:
                cpf = next(iter(by_name))
        aso_anchors.append({**info, "cpf": cpf, "name": name})

    # ASOs byte-a-byte idênticos não podem competir como dois atendimentos.
    # Os arquivos duplicados continuam preservados como fontes para remoção segura
    # somente depois que o prontuário e a cópia independente do ASO forem validados.
    aso_anchors = _deduplicate_aso_anchors(aso_anchors)

    # Mesmo sem ASO, os laudos que o próprio conteúdo identifica como UPSEG serão
    # retidos para conferência mais abaixo; não devem cair no fluxo comum isoladamente.

    # Atribui cada exame apenas quando o próprio conteúdo confirma a pessoa e não
    # contradiz CPF/data/tipo. Se faltar data e houver mais de um ASO da pessoa,
    # o documento fica fora dos pacotes para conferência pelo fluxo normal.
    groups_by_anchor = []
    for anchor in aso_anchors:
        anchor_key = anchor.get("cpf") or "NOME:" + normalize_text(anchor.get("name", ""))
        peer_anchors = [a for a in aso_anchors if (a.get("cpf") or "NOME:" + normalize_text(a.get("name", ""))) == anchor_key]
        anchor_date = anchor.get("date", "")
        anchor_name = anchor.get("name", "")
        anchor_birth_date = anchor.get("birth_date", "")
        # Alguns ASOs não trazem data de nascimento. Nesses casos, um laudo de data
        # exata já vinculado pelo nome e atendimento pode corroborar a data de nascimento
        # do laudo candidato que chegou um dia depois/antes.
        corroborating_birth_dates = set()
        for supporting_doc in document_info.values():
            if supporting_doc.get("error") or supporting_doc.get("is_aso"):
                continue
            supporting_delta = _signed_date_difference_days(supporting_doc.get("date", ""), anchor_date)
            if supporting_delta is None or abs(supporting_delta) > ASO_EXAM_DATE_WINDOW_DAYS:
                continue
            if not supporting_doc.get("birth_date"):
                continue
            supporting_name = supporting_doc.get("name", "")
            if not (supporting_name and anchor_name and names_match(supporting_name, anchor_name)):
                continue
            supporting_cpfs = set(supporting_doc.get("cpfs", set()))
            # Em prontuários consolidados de muitas páginas, o tipo de atendimento
            # pode não ser extraído de forma inequívoca (ou pode aparecer em mais
            # de um formulário). Quando o CPF explícito do prontuário coincide com
            # o CPF do ASO, nome + CPF + data do ASO são uma corroboração forte e
            # não exigimos também o campo de atendimento no documento de apoio.
            if anchor.get("cpf") and supporting_cpfs:
                if anchor["cpf"] not in supporting_cpfs:
                    continue
            elif supporting_doc.get("attendance_type") != anchor.get("attendance_type"):
                continue
            corroborating_birth_dates.add(supporting_doc["birth_date"])
        matched = []
        date_review_candidates = []
        date_window_matches = []
        for candidate in document_info.values():
            if candidate.get("error") or candidate.get("is_aso"):
                continue
            text = candidate.get("full", "")
            visual_radiography_match = bool(
                candidate.get("visual_radiography_candidate")
                and (anchor.get("requested_exam_keys", set()) & CHECKLIST_RX_KEYS)
            )
            candidate_exam_keys = set(candidate.get("exam_keys", set()))
            candidate_checklist_keys = set(candidate.get("checklist_exam_keys", set()))
            checklist_requested_match = bool(candidate_checklist_keys & anchor.get("requested_exam_keys", set()))
            if candidate.get("visual_radiography_candidate"):
                candidate_exam_keys.discard("RADIOGRAFIA_VISUAL_CANDIDATA")
                if visual_radiography_match:
                    candidate_exam_keys.add("RADIOGRAFIA")
            if not candidate_exam_keys and not candidate.get("clinical_form") and not visual_radiography_match and not checklist_requested_match:
                continue
            if not candidate.get("clinic_signal") and not visual_radiography_match:
                continue

            # CPF explícito em documento auxiliar tem de coincidir com o CPF do ASO.
            doc_cpfs = set(candidate.get("cpfs", set()))
            if anchor.get("cpf") and doc_cpfs and anchor["cpf"] not in doc_cpfs:
                continue
            if not anchor.get("cpf") and doc_cpfs:
                continue

            doc_name = candidate.get("name", "")
            name_match = bool(doc_name and anchor_name and
                              (names_match(doc_name, anchor_name) or
                               name_tokens_compatible(doc_name, anchor_name) or
                               name_tokens_compatible(anchor_name, doc_name)))
            if not name_match and anchor_name:
                name_match = _content_has_person(text, anchor_name)
            if not name_match:
                continue

            doc_date = candidate.get("date", "")
            doc_attendance = candidate.get("attendance_type", "")
            anchor_attendance = anchor.get("attendance_type", "")
            if doc_attendance and anchor_attendance and doc_attendance != anchor_attendance:
                continue

            # Janela de associação do mesmo atendimento: até 3 dias antes/depois do ASO.
            # A associação automática exige nome exato, mesmo atendimento e CPF ou nascimento
            # corroborado. Quando falta a confirmação forte de identidade, o documento vira
            # candidato de conferência manual, sem ser associado silenciosamente.
            if doc_date and anchor_date and doc_date != anchor_date:
                delta_days = _signed_date_difference_days(doc_date, anchor_date)
                requested_match_for_date_review = bool(
                    (candidate_exam_keys | candidate_checklist_keys)
                    & set(anchor.get("requested_exam_keys", set()))
                ) or bool(candidate.get("clinical_form"))
                candidate_birth_date = candidate.get("birth_date", "")
                cpf_confirmed = bool(anchor.get("cpf") and doc_cpfs and anchor["cpf"] in doc_cpfs)
                birth_date_confirmed = bool(
                    candidate_birth_date
                    and (
                        (anchor_birth_date and anchor_birth_date == candidate_birth_date)
                        or (
                            len(corroborating_birth_dates) == 1
                            and candidate_birth_date in corroborating_birth_dates
                        )
                    )
                )
                exact_name_confirmed = bool(
                    doc_name and anchor_name and names_match(doc_name, anchor_name)
                )
                same_attendance_confirmed = bool(
                    doc_attendance and anchor_attendance and doc_attendance == anchor_attendance
                )
                if (
                    delta_days is None
                    or not _within_aso_exam_date_window(doc_date, anchor_date)
                    or not requested_match_for_date_review
                    or not exact_name_confirmed
                    or not same_attendance_confirmed
                ):
                    continue

                candidate = dict(candidate)
                candidate["date_delta_days"] = delta_days
                date_evidence = {
                    "source": str(candidate.get("path", "")),
                    "filename": candidate.get("path").name if candidate.get("path") else "Documento sem nome",
                    "exam_date": doc_date,
                    "aso_date": anchor_date,
                    "delta_days": delta_days,
                    "attendance_type": doc_attendance,
                    "exam_keys": sorted(candidate_exam_keys | candidate_checklist_keys),
                    "birth_date": candidate_birth_date,
                    "birth_date_confirmed": birth_date_confirmed,
                    "birth_date_corroboration": (
                        "prontuário/documento da mesma pessoa (CPF + nome + data do ASO)"
                        if birth_date_confirmed and not anchor_birth_date else
                        "data de nascimento igual à do ASO" if birth_date_confirmed else "não corroborada"
                    ),
                    "cpf_confirmed": cpf_confirmed,
                    "identity_basis": (
                        "CPF explícito coincidente no próprio laudo" if cpf_confirmed else
                        "nascimento corroborado por documento com mesmo CPF, nome e data do ASO"
                        if birth_date_confirmed else "identidade e atendimento aguardando conferência"
                    ),
                }
                if cpf_confirmed or birth_date_confirmed:
                    date_window_matches.append(date_evidence)
                    candidate["date_window_auto_match"] = True
                else:
                    date_review_candidates.append(date_evidence)
                    candidate["date_mismatch_pending_review"] = True
            if not doc_date and len(peer_anchors) > 1:
                continue
            if visual_radiography_match:
                candidate = dict(candidate)
                candidate["exam_keys"] = candidate_exam_keys
                candidate["visual_radiography_confirmed_by_aso"] = True
            matched.append(candidate)

        # Remove referências repetidas ao mesmo PDF. Um único laudo compatível já é
        # suficiente para reter ASO + laudo juntos para conferência; não para arquivar.
        matched = list({str(m["path"]): m for m in matched}.values())
        # Exige mais de um documento com identificação textual da clínica UPSEG.
        # Outros laudos do mesmo atendimento (ex.: avaliação psicossocial Passaúra)
        # podem entrar quando CPF/nome/data os vinculam ao mesmo pacote.
        upseg_branded_count = sum(1 for doc in matched if doc.get("upseg_brand_signal"))
        # Um ASO acompanhado de ao menos um laudo UPSEG é tratado como pacote clínico.
        # Se os dados não bastarem para consolidar dois ou mais laudos, o conjunto
        # vai para conferência como um pacote, em vez de liberar ASO/exame isolados.
        complementary_evidence = bool(matched) and all(
            doc.get("clinic_signal") or doc.get("visual_radiography_candidate")
            for doc in matched
        )
        if matched and (upseg_branded_count >= 1 or (complement_mode and complementary_evidence)):
            groups_by_anchor.append((anchor, matched))

    # Resolve possíveis sobreposições: um PDF só pode pertencer a um atendimento.
    membership = defaultdict(list)
    for idx, (anchor, matched) in enumerate(groups_by_anchor):
        for doc in matched:
            membership[str(doc["path"])].append(idx)
    items, results, consumed = [], [], set()
    ready_count = review_count = new_people = 0
    processed_anchors = set()

    for group_index, (anchor, matched) in enumerate(groups_by_anchor):
        aso_path = anchor["path"]
        if str(aso_path) in processed_anchors:
            continue
        ambiguous = [doc for doc in matched if len(membership[str(doc["path"])]) > 1]
        matched = [doc for doc in matched if len(membership[str(doc["path"])]) == 1]
        if not matched:
            continue

        cpf = anchor.get("cpf") or ""
        employee_from_aso = anchor.get("name", "")
        attendance_type = anchor.get("attendance_type", "")
        date_display = anchor.get("date", "")
        errors = []
        employee = ""
        folder_name = ""
        folder_reason = "Identidade extraída do conteúdo do ASO e corroborada pelos laudos"
        if not cpf and employee_from_aso:
            by_name = find_cpf_by_exact_name(employee_from_aso)
            if len(by_name) == 1:
                cpf = next(iter(by_name))
        if not employee_from_aso:
            errors.append("Nome do colaborador não foi identificado no conteúdo do ASO")
        if not cpf and not employee_from_aso:
            errors.append("CPF e nome do colaborador não identificados no conteúdo do ASO")
        if not date_display:
            errors.append("Data do ASO não foi identificada com segurança no conteúdo")
        if not attendance_type:
            errors.append("Tipo de atendimento não foi confirmado no campo marcado do ASO")
        if ambiguous:
            errors.append("Há exames compatíveis com mais de um atendimento do mesmo colaborador; conferir associação")

        if cpf and cpf in known_cpfs:
            aliases = get_alias_names(cpf)
            canonical_row = get_collaborator(cpf)
            canonical_name = canonical_row[0] if canonical_row else employee_from_aso
            if employee_from_aso and not any(
                names_match(employee_from_aso, alias) or name_tokens_compatible(employee_from_aso, alias)
                or name_tokens_compatible(alias, employee_from_aso)
                for alias in (aliases | {normalize_text(canonical_name)})
            ):
                errors.append("Nome do ASO não confere com o cadastro Benner para o CPF identificado")
                employee = employee_from_aso
                folder_name = safe_filename(employee_from_aso)
            else:
                employee, folder_name = get_or_create_local_person("CPF:" + cpf, cpf, canonical_name, "BENNER_UPSEG_OCR")
        elif cpf and valid_cpf(cpf) and employee_from_aso:
            if not local_person_exists("CPF:" + cpf):
                new_people += 1
            employee, folder_name = get_or_create_local_person(
                "CPF:" + cpf, cpf, employee_from_aso, "UPSEG_OCR_CONTEUDO"
            )
        elif employee_from_aso:
            # Sem CPF, só abre cadastro provisório quando o nome aparece no ASO e
            # os laudos associados repetem esse nome; nunca usa código do arquivo.
            if all(_content_has_person(doc.get("full", ""), employee_from_aso) or
                   (doc.get("name") and (names_match(doc["name"], employee_from_aso) or
                    name_tokens_compatible(doc["name"], employee_from_aso))) for doc in matched):
                person_key = "NOME:" + normalize_text(employee_from_aso)
                if not local_person_exists(person_key):
                    new_people += 1
                employee, folder_name = get_or_create_local_person(person_key, None, employee_from_aso, "UPSEG_OCR_SEM_CPF")
            else:
                errors.append("Nome do ASO não foi corroborado pelos laudos do atendimento")

        # Deduplicação pelo conteúdo visual/textual; não usa o identificador do arquivo.
        unique_exam_paths, duplicate_paths, seen_signatures = [], [], set()
        exam_keys, total_pages = set(), 0
        for doc in sorted(matched, key=lambda d: (not d.get("clinical_form", False), d.get("date", ""), d["path"].name.casefold())):
            signature = doc.get("duplicate_signature") or _duplicate_signature_digest(doc["path"])
            doc["duplicate_signature"] = signature
            if signature in seen_signatures:
                duplicate_paths.append(doc["path"])
                continue
            seen_signatures.add(signature)
            unique_exam_paths.append(doc["path"])
            total_pages += len(doc.get("pages", []))
            exam_keys.update(doc.get("exam_keys", set()))

        if len(unique_exam_paths) < 2:
            errors.append("Não há quantidade suficiente de laudos distintos para montar o prontuário")
        if employee and folder_name and not errors:
            resolved_folder, folder_reason = resolve_existing_dossier_folder(cpf or None, employee, folder_name)
            if not resolved_folder:
                errors.append(folder_reason or "Não foi possível validar a pasta oficial")
            else:
                folder_name = resolved_folder
                update_local_folder_name(cpf or None, employee, folder_name)

        # Guarda os bloqueios independentes da data antes de exigir aprovação humana.
        base_errors = list(errors)
        required_date_review = bool(date_review_candidates)
        if required_date_review:
            errors.append(
                f"{len(date_review_candidates)} laudo(s) com diferença de até 3 dias exigem confirmação manual da associação"
            )
        non_quantity_base_errors = [
            error for error in base_errors
            if "QUANTIDADE SUFICIENTE DE LAUDOS DISTINTOS" not in normalize_text(error)
        ]
        can_be_ready_after_date_review = (
            not non_quantity_base_errors
            and bool(employee and folder_name and date_display and attendance_type and unique_exam_paths)
        )

        checklist = compare_aso_exam_checklist(anchor.get("requested_exam_details", {}), matched)
        checklist_missing_text = "; ".join(checklist.get("missing", []))
        checklist_uncertain_text = "; ".join(checklist.get("uncertain", []))
        if checklist.get("state") == "faltando":
            checklist_status_text = "ALERTA — exame(s) marcado(s) no ASO não localizado(s) nos PDFs associados"
        elif checklist.get("state") == "inconclusivo":
            checklist_status_text = "CONFERIR — não foi possível confirmar todas as correspondências dos exames"
        elif checklist.get("state") == "completo":
            checklist_status_text = "COMPLETO — exames marcados no ASO localizados nos PDFs associados"
        else:
            checklist_status_text = checklist.get("summary", "Checklist não disponível")

        duplicate_aso_paths = list(anchor.get("duplicate_aso_paths", []))
        source_paths = [aso_path] + duplicate_aso_paths + [doc["path"] for doc in matched] + duplicate_paths
        source_paths = list(dict.fromkeys(source_paths))
        consumed.update(str(path) for path in source_paths)
        processed_anchors.add(str(aso_path))
        ready = not errors and bool(employee and folder_name and date_display and attendance_type and unique_exam_paths)
        status = "PRONTO PARA AGRUPAR APÓS CONFIRMAÇÃO" if ready else "CONFERIR - " + "; ".join(dict.fromkeys(errors))
        if ready:
            ready_count += 1
        else:
            review_count += 1

        employee_root = DOSSIER_DIR / safe_filename(folder_name) if folder_name else None
        attendance_folder = attendance_folder_path(employee_root, attendance_type, date_display) if employee_root and date_display else employee_root
        prontuario_dest = str(attendance_folder / f"PRONTUARIO - {safe_filename(folder_name)} - {date_display}.pdf") if attendance_folder else ""
        aso_dest = str(attendance_folder / f"ASO - {safe_filename(folder_name)} - {date_display}.pdf") if attendance_folder else ""
        display_name = f"PACOTE CLÍNICO — {employee or employee_from_aso or 'IDENTIDADE A CONFERIR'} — {len(source_paths)} PDFs"
        methods = sorted({doc.get("method", "") for doc in [anchor] + matched if doc.get("method")})
        visual_radiography_included = any(doc.get("visual_radiography_confirmed_by_aso") for doc in matched)
        date_review_text = " | ".join(
            f"{candidate['filename']}: laudo {candidate['exam_date']} x ASO {candidate['aso_date']} "
            f"({candidate['delta_days']:+d} dia(s)); identidade: {candidate.get('identity_basis', 'conferir')}"
            for candidate in date_review_candidates
        )
        report_row = {
            "Arquivo original": display_name,
            "Arquivos originais do pacote": " | ".join(path.name for path in source_paths),
            "Tipo identificado": "PACOTE CLÍNICO AGRUPADO PELO CONTEÚDO",
            "Tipo de atendimento": attendance_type or "NÃO IDENTIFICADO",
            "Critério de classificação": ("Conteúdo OCR/texto e imagem: identidade + data + tipo marcado no ASO; radiografia visual confirmada pela lista do ASO. Códigos e nomes dos arquivos ignorados." if visual_radiography_included else "Conteúdo OCR/texto: CPF, nome, data e tipo marcados no ASO; laudos associados por identidade e data. Códigos e nomes dos arquivos ignorados."),
            "Tipos de exames detectados": ", ".join(sorted(exam_keys)),
            "Páginas analisadas": total_pages + len(anchor.get("pages", [])),
            "Páginas com ASO": anchor.get("aso_count", 1),
            "ASO no prontuário": "ASO separado; não entra no prontuário consolidado",
            "ASO separado": "SIM — ASO identificado pelo conteúdo",
            "Destino do ASO separado": aso_dest if ready else "",
            "Erro ao separar ASO": "",
            "Colaborador": employee or employee_from_aso,
            "CPF mascarado": mask_cpf(cpf) if cpf else "não identificado",
            "Identificação": folder_reason,
            "Data no nome": date_display or "não identificada",
            "Origem da data": anchor.get("date_reason", "Data lida no conteúdo do ASO"),
            "Método de leitura": "; ".join(methods) or "Texto/OCR do conteúdo",
            "Exames marcados no ASO": "; ".join(checklist.get("requested", [])),
            "Exames localizados nos PDFs associados": "; ".join(checklist.get("found", [])),
            "Exames não localizados": checklist_missing_text,
            "Correspondências para conferência": checklist_uncertain_text,
            "Divergências de data para conferência": date_review_text,
            "Status da associação por data": (
                "AGUARDANDO CONFIRMAÇÃO MANUAL" if required_date_review else
                "ASSOCIADO AUTOMATICAMENTE — JANELA DE ATÉ 3 DIAS" if date_window_matches else
                "DATA COMPATÍVEL"
            ),
            "Status da conferência de exames": checklist_status_text,
            "Duplicados não incluídos": len(duplicate_paths) + len(duplicate_aso_paths),
            "Arquivos duplicados": " | ".join(path.name for path in (duplicate_paths + duplicate_aso_paths)),
            "ASOs duplicados idênticos consolidados": len(duplicate_aso_paths),
            "Exames associados dentro da janela de 3 dias": " | ".join(
                f"{entry['filename']}: {entry['exam_date']} ({entry['delta_days']:+d} dia(s) do ASO)"
                for entry in date_window_matches
            ),
            "PDFs originais consolidados": len(unique_exam_paths),
            "Resultado": status,
            "Destino final": (prontuario_dest + " + " + aso_dest) if ready else "PENDENTES_CONFERENCIA",
        }
        row_index = len(results)
        item = {
            "source": str(aso_path), "display_name": display_name, "ready": ready,
            "folder_name": folder_name, "doc_type": "PRONTUARIO", "employee": employee or employee_from_aso,
            "date": date_display, "attendance_type": attendance_type,
            "attendance_source": anchor.get("attendance_source", "Tipo marcado no conteúdo do ASO"),
            "row_index": row_index,
            "sha256": hashlib.sha256("|".join(file_sha256(path) for path in source_paths).encode("utf-8")).hexdigest(),
            "aso_candidates": [], "extract_aso_pages": [], "is_upseg_group": True,
            "source_files": [str(path) for path in source_paths],
            "exam_sources": [str(path) for path in unique_exam_paths],
            "aso_source": str(aso_path), "duplicate_sources": [str(path) for path in (duplicate_paths + duplicate_aso_paths)],
            "source_count": len(source_paths), "unique_pages": total_pages,
            "exam_checklist": checklist,
            "date_review_candidates": date_review_candidates,
            "date_window_matches": date_window_matches,
            "date_review_required": required_date_review,
            "date_review_approved": False,
            "date_review_base_errors": base_errors,
            "can_be_ready_after_date_review": can_be_ready_after_date_review,
        }
        items.append(item)
        results.append(report_row)
        if progress_callback:
            progress_callback(0.2, f"Pacote clínico por conteúdo identificado: {employee or employee_from_aso}")

    # Laudos que o próprio conteúdo identifica como UPSEG, mas que não puderam ser
    # associados com segurança a um ASO, também ficam em PENDENTES_CONFERENCIA.
    # Isso impede que audiometria/espirometria de um pacote incompleto sejam arquivadas
    # isoladamente pelo fluxo comum. A identificação continua sendo pelo conteúdo.
    for info in document_info.values():
        path = info.get("path")
        if not path or str(path) in consumed or info.get("error") or info.get("is_aso"):
            continue
        if not info.get("upseg_brand_signal"):
            continue
        if not info.get("exam_keys") and not info.get("clinical_form"):
            continue
        consumed.add(str(path))
        review_count += 1
        employee_label = info.get("name") or "IDENTIDADE A CONFERIR"
        reason = "Laudo UPSEG identificado pelo conteúdo, mas não associado com segurança a um ASO/atendimento. Conferir identidade, data e tipo antes de arquivar."
        row = {
            "Arquivo original": path.name,
            "Arquivos originais do pacote": path.name,
            "Tipo identificado": "LAUDO CLÍNICO UPSEG",
            "Tipo de atendimento": info.get("attendance_type") or "NÃO IDENTIFICADO",
            "Critério de classificação": "Conteúdo OCR/texto; nome/código do arquivo ignorado.",
            "Tipos de exames detectados": ", ".join(sorted(info.get("exam_keys", set()))),
            "Páginas analisadas": len(info.get("pages", [])),
            "Páginas com ASO": 0,
            "ASO no prontuário": "Não aplicável — laudo sem ASO",
            "ASO separado": "Não aplicável",
            "Destino do ASO separado": "",
            "Erro ao separar ASO": "",
            "Colaborador": employee_label,
            "CPF mascarado": mask_cpf(info.get("cpf")) if info.get("cpf") else "não identificado",
            "Identificação": "Dados extraídos do conteúdo; associação ao atendimento não confirmada",
            "Data no nome": info.get("date") or "não identificada",
            "Origem da data": info.get("date_reason", "Data não confirmada no conteúdo"),
            "Método de leitura": info.get("method", "OCR/texto do conteúdo"),
            "Resultado": "CONFERIR - " + reason,
            "Destino final": "PENDENTES_CONFERENCIA",
        }
        row_index = len(results)
        results.append(row)
        items.append({
            "source": str(path), "display_name": f"LAUDO UPSEG — {employee_label}",
            "ready": False, "folder_name": "", "doc_type": "PRONTUARIO",
            "employee": employee_label, "date": info.get("date", ""),
            "attendance_type": info.get("attendance_type", ""),
            "row_index": row_index, "sha256": file_sha256(path),
            "aso_candidates": [], "extract_aso_pages": [], "is_upseg_group": True,
            "source_files": [str(path)], "aso_source": "", "exam_sources": [],
            "source_count": 1, "unique_pages": len(info.get("pages", [])),
            "manual_is_aso": False,
            "manual_name": info.get("name") or "",
            "manual_cpf": info.get("cpf") or "",
            "manual_date": info.get("date") or "",
            "manual_exam_keys": set(info.get("exam_keys", set())),
            "manual_checklist_exam_keys": set(info.get("checklist_exam_keys", set())),
            "manual_clinical_form": bool(info.get("clinical_form")),
            "manual_visual_radiography_candidate": bool(info.get("visual_radiography_candidate")),
        })

    return items, consumed, ready_count, review_count, new_people, results, content_cache, document_info

def apply_date_review_approvals(analysis: dict, approvals: dict[int, bool]) -> None:
    """Aplica confirmações explícitas para exames até três dias do ASO quando falta evidência forte de identidade."""
    items = analysis.get("items", [])
    results = analysis.get("results", [])
    for item_index, item in enumerate(items):
        candidates = item.get("date_review_candidates", [])
        if not candidates:
            continue
        approved = bool(approvals.get(item_index, False))
        item["date_review_approved"] = approved
        row_index = item.get("row_index")
        if row_index is None or not (0 <= int(row_index) < len(results)):
            continue
        row = results[int(row_index)]
        base_errors = list(item.get("date_review_base_errors", []))
        non_quantity_base_errors = [
            error for error in base_errors
            if "QUANTIDADE SUFICIENTE DE LAUDOS DISTINTOS" not in normalize_text(str(error))
        ]
        can_be_ready = bool(item.get("can_be_ready_after_date_review"))
        if approved and can_be_ready and not non_quantity_base_errors:
            item["date_review_required"] = False
            row["Status da associação por data"] = "CONFIRMADA MANUALMENTE — diferença de até 3 dias"
            previous_uncertain = row.get("Correspondências para conferência", "")
            approval_note = "Associação do(s) laudo(s) com diferença de até 3 dias confirmada manualmente pelo usuário."
            row["Correspondências para conferência"] = "; ".join(
                value for value in (previous_uncertain, approval_note) if value
            )
            if base_errors:
                # A data foi resolvida, mas a Central deve resolver separadamente
                # a quantidade mínima. Assim o usuário pode anexar outro laudo
                # ou confirmar manualmente um pacote com somente esse bloqueio.
                item["ready"] = False
                reason = "; ".join(base_errors)
                row["Resultado"] = "CONFERIR — " + reason
                row["Destino final"] = "CENTRAL DE CONFERÊNCIA — QUANTIDADE DE LAUDOS"
            else:
                item["ready"] = True
                row["Resultado"] = "PRONTO PARA AGRUPAR APÓS CONFIRMAÇÃO — divergência de data aceita manualmente"
                row["Destino final"] = (
                    f"PRONTUARIO + ASO — {item.get('employee', '')} / "
                    f"{item.get('attendance_type', '')} / {item.get('date', '')}"
                )
        else:
            item["ready"] = False
            item["date_review_required"] = True
            if approved and base_errors:
                reason = "A data foi confirmada, mas existem outros bloqueios: " + "; ".join(base_errors)
                row["Resultado"] = "CONFERIR — " + reason
            else:
                row["Resultado"] = "CONFERIR — associação com diferença de até 3 dias aguardando confirmação manual"
            row["Status da associação por data"] = "AGUARDANDO CONFIRMAÇÃO MANUAL"
            row["Destino final"] = "PENDENTES_CONFERENCIA"

    analysis["ready"] = sum(1 for item in items if item.get("ready"))
    analysis["review"] = sum(1 for item in items if not item.get("ready"))
    upseg_items = [item for item in items if item.get("is_upseg_group")]
    ready_upseg_items = [item for item in upseg_items if item.get("ready")]
    analysis["upseg_group_count"] = len(ready_upseg_items)
    analysis["upseg_pending_count"] = len(upseg_items) - len(ready_upseg_items)
    analysis["upseg_pdf_count"] = sum(int(item.get("source_count", 0) or 0) for item in ready_upseg_items)
    checklist_items = [
        item for item in items
        if item.get("exam_checklist")
        and item["exam_checklist"].get("state") not in {"sem_lista", "nenhum_marcado"}
    ]
    analysis["exam_checklist_count"] = len(checklist_items)
    analysis["exam_checklist_alert_count"] = sum(
        1 for item in checklist_items
        if item["exam_checklist"].get("state") in {"faltando", "inconclusivo"}
    )



def _page_is_visually_blank_for_aso(page) -> bool:
    """Retorna True somente quando a página não tem texto e quase nenhum pixel não branco.

    A verificação é usada exclusivamente para limpar a cópia independente do ASO.
    Em caso de dúvida ou erro de renderização, a página é preservada.
    """
    try:
        if str(page.get_text("text") or "").strip():
            return False
        if fitz is None:
            return False
        pix = page.get_pixmap(
            matrix=fitz.Matrix(0.75, 0.75),
            colorspace=fitz.csGRAY,
            alpha=False,
        )
        samples = pix.samples
        if not samples:
            return False
        # Margem conservadora para ruído de digitalização: até 8 pixels escuros
        # (ou 0,001% da página) ainda pode ser uma folha vazia.
        dark_pixels = sum(1 for value in samples if value < 245)
        blank_limit = max(8, int(len(samples) * 0.00001))
        return dark_pixels <= blank_limit
    except Exception:
        # Falha de leitura nunca deve apagar uma página: preserva por segurança.
        return False


def create_single_page_aso_copy(source_path: Path, target_path: Path) -> dict:
    """Gera uma cópia de ASO de uma página, removendo somente páginas visualmente vazias.

    O PDF original não é alterado. Se restarem zero ou mais de uma página com conteúdo,
    a função falha e mantém a validação conservadora já existente.
    """
    if fitz is None:
        raise RuntimeError("PyMuPDF não está disponível para validar o ASO.")

    with fitz.open(source_path) as source:
        if source.is_encrypted or len(source) == 0:
            raise IOError("O ASO original está protegido ou não contém páginas.")
        original_page_count = len(source)

        kept_indexes = [
            index for index, page in enumerate(source)
            if not _page_is_visually_blank_for_aso(page)
        ]
        blank_count = len(source) - len(kept_indexes)

        if len(kept_indexes) != 1:
            raise IOError(
                f"O ASO possui {len(kept_indexes)} página(s) com conteúdo após a verificação "
                f"de páginas vazias. Nenhuma página foi descartada do original; "
                "é necessária conferência manual."
            )

        if len(source) == 1 and kept_indexes == [0]:
            # Mantém byte a byte o PDF normal de uma página.
            shutil.copy2(source_path, target_path)
        else:
            # Recria somente a cópia independente com a página válida.
            # O original utilizado no prontuário permanece intacto.
            with fitz.open() as cleaned:
                cleaned.insert_pdf(
                    source,
                    from_page=kept_indexes[0],
                    to_page=kept_indexes[0],
                )
                metadata = source.metadata or {}
                safe_metadata = {
                    key: metadata[key]
                    for key in (
                        "title", "author", "subject", "keywords",
                        "creator", "producer", "creationDate", "modDate",
                    )
                    if metadata.get(key)
                }
                if safe_metadata:
                    cleaned.set_metadata(safe_metadata)
                cleaned.save(target_path, garbage=4, deflate=True)

    return {
        "original_pages": original_page_count,
        "kept_pages": len(kept_indexes),
        "blank_pages_removed": blank_count,
        "kept_page_numbers": [index + 1 for index in kept_indexes],
    }


def create_upseg_merged_pdf(source_paths: list[Path], temp_path: Path) -> int:
    """Monta o prontuário único mantendo todas as páginas e PDFs multi-exame."""
    if fitz is None:
        raise RuntimeError("PyMuPDF não está disponível para montar o prontuário da clínica.")
    expected_pages = 0
    with fitz.open() as merged:
        for source_path in source_paths:
            with fitz.open(source_path) as source_doc:
                if source_doc.is_encrypted or len(source_doc) == 0:
                    raise ValueError(f"Documento inválido no pacote: {source_path.name}")
                expected_pages += len(source_doc)
                merged.insert_pdf(source_doc)
        merged.set_metadata({
            "title": f"PRONTUARIO - PACOTE UPSEG",
            "subject": "Prontuário consolidado a partir dos PDFs do atendimento da clínica credenciada",
            "creator": "Organizador Medicina",
        })
        merged.save(temp_path, garbage=4, deflate=True)
    with fitz.open(temp_path) as check_doc:
        if len(check_doc) != expected_pages or len(check_doc) == 0:
            raise IOError("A validação do prontuário consolidado falhou na contagem de páginas.")
    return expected_pages



def apply_checklist_movement_result(item: dict, row: dict, base_result: str) -> str:
    """Registra claramente o estado do checklist sem bloquear uma movimentação segura.

    Esta política não altera identidade, associação, data, tipo de atendimento ou
    validação estrutural dos PDFs. Ela apenas preserva o alerta do checklist no
    resultado final depois que o documento foi efetivamente movimentado.
    """
    checklist = item.get("exam_checklist") or {}
    state = str(checklist.get("state") or "sem_checklist")
    missing = [str(value) for value in checklist.get("missing", []) if str(value).strip()]
    uncertain = [str(value) for value in checklist.get("uncertain", []) if str(value).strip()]

    row["Política de movimentação do checklist"] = (
        "ALERTAS DE CHECKLIST NÃO BLOQUEIAM A MOVIMENTAÇÃO; "
        "IDENTIDADE E ASSOCIAÇÃO SEGURAS CONTINUAM OBRIGATÓRIAS"
    )
    row["Exames não localizados no momento da movimentação"] = "; ".join(missing)
    row["Correspondências inconclusivas no momento da movimentação"] = "; ".join(uncertain)

    if state == "faltando":
        if missing and uncertain:
            dossier_status = "MOVIMENTADO COM RESSALVAS — EXAMES NÃO LOCALIZADOS E ITENS INCONCLUSIVOS"
        else:
            dossier_status = "MOVIMENTADO COM RESSALVAS — EXAMES NÃO LOCALIZADOS"
        detail = "; ".join(missing) if missing else "há exame(s) marcado(s) sem correspondência confirmada"
        if uncertain:
            detail += "; inconclusivos: " + "; ".join(uncertain)
        row["Situação do checklist após movimentação"] = "INCOMPLETO — EXAMES NÃO LOCALIZADOS"
        row["Situação do dossiê"] = "MOVIMENTADO COM RESSALVAS"
        row["Resultado"] = f"{base_result} — {dossier_status}: {detail}"
    elif state == "inconclusivo" or uncertain:
        detail = "; ".join(uncertain) if uncertain else str(checklist.get("summary", "correspondência inconclusiva"))
        row["Situação do checklist após movimentação"] = "INCONCLUSIVO — CONFERÊNCIA NECESSÁRIA"
        row["Situação do dossiê"] = "MOVIMENTADO COM RESSALVAS"
        row["Resultado"] = f"{base_result} — MOVIMENTADO COM RESSALVAS: checklist inconclusivo: {detail}"
    elif state == "completo":
        row["Situação do checklist após movimentação"] = "COMPLETO — EXAMES MARCADOS LOCALIZADOS"
        row["Situação do dossiê"] = "MOVIMENTADO — CHECKLIST COMPLETO"
        row["Resultado"] = f"{base_result} — CHECKLIST COMPLETO"
    elif state == "nenhum_marcado":
        row["Situação do checklist após movimentação"] = "NENHUM EXAME MARCADO NO ASO"
        row["Situação do dossiê"] = "MOVIMENTADO — SEM EXAMES MARCADOS"
        row["Resultado"] = f"{base_result} — nenhum exame complementar marcado no ASO"
    elif state == "sem_lista":
        row["Situação do checklist após movimentação"] = "NÃO AVALIADO — LISTA NÃO LOCALIZADA"
        row["Situação do dossiê"] = "MOVIMENTADO — CHECKLIST NÃO DISPONÍVEL"
        row["Resultado"] = f"{base_result} — checklist não disponível"
    else:
        row["Situação do checklist após movimentação"] = "NÃO APLICÁVEL"
        row["Situação do dossiê"] = "MOVIMENTADO"
        row["Resultado"] = base_result

    return str(row.get("Situação do dossiê", "MOVIMENTADO"))


def execute_upseg_group(item: dict, row: dict, output_root: Path, progress_callback=None) -> dict:
    """Cria PRONTUARIO + ASO final; só apaga PDFs individuais após validar ambos."""
    if fitz is None:
        raise RuntimeError("PyMuPDF não está disponível para consolidar o pacote da clínica.")
    employee = item["folder_name"]
    date_display = item["date"]
    employee_root = output_root / safe_filename(employee)
    employee_folder = attendance_folder_path(employee_root, item.get("attendance_type", ""), date_display)
    employee_folder.mkdir(parents=True, exist_ok=True)
    prontuario_dest = make_nonconflicting_dated_path(employee_folder, "PRONTUARIO", employee, date_display)
    aso_dest = make_nonconflicting_dated_path(employee_folder, "ASO", employee, date_display)
    if prontuario_dest == aso_dest:
        raise RuntimeError("Os nomes finais do prontuário e do ASO colidiram.")

    token = uuid.uuid4().hex
    temp_prontuario = employee_folder / f".UPSEG_PRONTUARIO_{token}.tmp.pdf"
    temp_aso = employee_folder / f".UPSEG_ASO_{token}.tmp.pdf"
    published = []
    source_files = [Path(p) for p in item.get("source_files", [])]
    source_hashes = {str(p): file_sha256(p) for p in source_files if p.exists()}
    exam_sources = [Path(p) for p in item.get("exam_sources", [])]
    aso_source = Path(item["aso_source"])
    try:
        if progress_callback:
            progress_callback(0.72, f"Montando prontuário único de {employee}...")
        expected_pages = create_upseg_merged_pdf(exam_sources, temp_prontuario)
        aso_copy_info = create_single_page_aso_copy(aso_source, temp_aso)
        with fitz.open(temp_aso) as aso_check:
            if len(aso_check) != 1 or aso_check.is_encrypted:
                raise IOError("A cópia final do ASO não passou na validação de uma página.")
        row["Páginas originais do ASO"] = aso_copy_info["original_pages"]
        row["Páginas válidas mantidas no ASO"] = aso_copy_info["kept_pages"]
        row["Páginas em branco removidas da cópia do ASO"] = aso_copy_info["blank_pages_removed"]
        row["Páginas mantidas do ASO"] = ", ".join(str(value) for value in aso_copy_info["kept_page_numbers"])
        if aso_copy_info["blank_pages_removed"]:
            row["Observação sobre ASO"] = (
                f'{aso_copy_info["blank_pages_removed"]} página(s) visualmente vazia(s) removida(s) '
                "somente da cópia independente; original preservado no processamento."
            )
        else:
            row["Observação sobre ASO"] = "Nenhuma página vazia removida; cópia independente preservada."
        if file_sha256(temp_prontuario) == file_sha256(temp_aso):
            raise IOError("O prontuário consolidado e o ASO ficaram idênticos; operação cancelada.")

        # Publica os dois finais somente depois de ambos os temporários estarem válidos.
        os.replace(temp_prontuario, prontuario_dest)
        published.append(prontuario_dest)
        os.replace(temp_aso, aso_dest)
        published.append(aso_dest)
        with fitz.open(prontuario_dest) as check_pront:
            if len(check_pront) != expected_pages:
                raise IOError("A validação final do prontuário falhou após a publicação.")
        with fitz.open(aso_dest) as check_aso:
            if len(check_aso) != 1:
                raise IOError("A validação final do ASO falhou após a publicação.")

        # Só após os dois arquivos finais estarem completos, conferidos e publicados
        # removemos as fontes individuais conforme a opção solicitada: SOMENTE_FINAL.
        delete_errors = []
        for original in source_files:
            try:
                original.unlink(missing_ok=True)
            except Exception as exc:
                delete_errors.append(f"{original.name}: {exc}")
        if delete_errors:
            base_result = "CONCLUÍDO COM SOBRAS NA ENTRADA — arquivos finais criados; alguns originais não puderam ser removidos: " + " | ".join(delete_errors)
        else:
            base_result = "PACOTE AGRUPADO — PRONTUÁRIO + ASO CRIADOS; ORIGINAIS INDIVIDUAIS REMOVIDOS"

        # Mantém visível o estado do checklist no resultado final; a ressalva
        # não desfaz nem bloqueia a movimentação quando identidade/associação foram confirmadas.
        apply_checklist_movement_result(item, row, base_result)

        with db_connect() as con:
            now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            for source in source_files:
                con.execute(
                    "INSERT INTO movement_log(sha256,original_name,destination_path,action,moved_at) VALUES(?,?,?,?,?)",
                    (source_hashes.get(str(source), item["sha256"]), source.name, str(prontuario_dest), "UPSEG_ORIGEM_CONSOLIDADA", now)
                )
            con.execute(
                "INSERT INTO movement_log(sha256,original_name,destination_path,action,moved_at) VALUES(?,?,?,?,?)",
                (file_sha256(prontuario_dest), prontuario_dest.name, str(prontuario_dest), "UPSEG_PRONTUARIO_GERADO", now)
            )
            con.execute(
                "INSERT INTO movement_log(sha256,original_name,destination_path,action,moved_at) VALUES(?,?,?,?,?)",
                (file_sha256(aso_dest), aso_dest.name, str(aso_dest), "UPSEG_ASO_SEPARADO", now)
            )
            con.commit()

        row["Destino final"] = f"{prontuario_dest} + {aso_dest}"
        row["ASO separado"] = "SIM — ASO independente da clínica"
        row["Destino do ASO separado"] = str(aso_dest)
        row["Erro ao separar ASO"] = ""
        row["Páginas analisadas"] = expected_pages + 1
        return {
            "prontuario": prontuario_dest,
            "aso": aso_dest,
            "pages": expected_pages,
            "sources_removed": len(source_files) - len([p for p in source_files if p.exists()]),
            "delete_errors": delete_errors,
        }
    except Exception:
        # Se a publicação parcial falhar, remove apenas os produtos recém-criados;
        # todas as fontes da entrada permanecem intactas para nova tentativa.
        for final_path in reversed(published):
            try:
                final_path.unlink(missing_ok=True)
            except Exception:
                pass
        raise
    finally:
        for temp in (temp_prontuario, temp_aso):
            try:
                temp.unlink(missing_ok=True)
            except Exception:
                pass

def move_upseg_group_to_pending(item: dict) -> list[str]:
    moved_paths = []
    for source_value in item.get("source_files", []):
        source = Path(source_value)
        if not source.exists():
            continue
        try:
            if source.resolve().parent == PENDING_DIR.resolve():
                moved_paths.append(str(source))
                continue
        except Exception:
            pass
        destination = unique_original_name_path(PENDING_DIR, source.name)
        move_file_verified(source, destination, file_sha256(source))
        moved_paths.append(str(destination))
    return moved_paths

def analyze_pdfs(progress_callback=None, checkpoint_dir: Path | str | None = None) -> dict:
    """Analisa PDFs comuns e agrupa pacotes UPSEG pelo conteúdo OCR/textual, sem mover nada."""
    init_db()
    ENTRY_DIR.mkdir(parents=True, exist_ok=True)
    files = sorted([p for p in ENTRY_DIR.iterdir() if p.is_file() and p.suffix.lower() == ".pdf"])
    if not files:
        return {"total": 0, "ready": 0, "review": 0, "new_people": 0, "items": [], "results": [],
                "upseg_group_count": 0, "upseg_pdf_count": 0, "upseg_duplicate_count": 0}

    known_cpfs = get_known_cpf_set()
    upseg_items, consumed_paths, upseg_ready, upseg_review, upseg_new, upseg_results, content_cache, _document_info = build_upseg_groups(
        files, known_cpfs, progress_callback=progress_callback, checkpoint_dir=checkpoint_dir
    )
    results = list(upseg_results)
    items = list(upseg_items)
    ready = upseg_ready
    review = upseg_review
    new_people = upseg_new
    normal_files = [p for p in files if str(p) not in consumed_paths]
    total_files = len(files)

    for file_index, pdf in enumerate(normal_files, start=1):
        global_index = len(consumed_paths) + file_index
        if progress_callback:
            progress_callback((global_index - 1) / max(1, total_files) * 0.65,
                              f"Analisando {global_index}/{total_files} — {pdf.name}")
        status = ""
        employee = ""
        folder_name = ""
        cpf = ""
        doc_type = ""
        output_path = ""
        classification_reason = ""
        identity_reason = ""
        exam_types_text = ""
        document_date = ""
        date_source = ""
        attendance_type = ""
        attendance_source = ""
        page_count = 0
        aso_pages = 0
        aso_candidates: list[dict] = []
        embedded_aso_checklist = None
        sha = file_sha256(pdf)
        read_method = "Não lido"
        pages_text = []
        analysis_pages = []
        subject_name = ""
        subject_reason = ""
        cpf_selected = None
        exam_keys = set()
        clinical_form = False

        try:
            if str(pdf) in content_cache and not isinstance(content_cache[str(pdf)], Exception):
                pages_text, read_method = content_cache[str(pdf)]
            elif str(pdf) in content_cache and isinstance(content_cache[str(pdf)], Exception):
                raise content_cache[str(pdf)]
            else:
                pages_text, read_method = extract_pdf_pages(
                    pdf, progress_callback=(
                        (lambda frac, msg: progress_callback(min(0.65, max(0.0, frac * 0.65)), msg))
                        if progress_callback else None
                    ), file_index=global_index, file_total=total_files
                )
            page_count = len(pages_text)
            analysis_pages = pages_for_document_analysis(pages_text)
            upseg_content_mode = "UPSEG" in normalize_text("\n".join(analysis_pages))
            # Para laudos que o próprio conteúdo identifica como UPSEG, até mesmo o
            # fluxo de contingência usa apenas o conteúdo; códigos/nome do arquivo não decidem.
            classification_name = "" if upseg_content_mode else pdf.name
            doc_type, classification_reason, exam_keys, aso_pages, clinical_form = classify_pages(classification_name, pages_text)
            exam_types_text = ", ".join(sorted(exam_keys))
            embedded_aso_checklist = None
            if doc_type == "PRONTUARIO" and aso_pages:
                aso_text = "\n".join(page for page in pages_text if page_is_aso(page))
                request_details = extract_aso_requested_exam_details(aso_text)
                non_aso_docs = [{
                    "full": "\n".join(page for page in analysis_pages if not page_is_aso(page)),
                    "analysis_pages": [page for page in analysis_pages if not page_is_aso(page)],
                    "clinical_form": any(page_is_clinical_form(page) for page in analysis_pages if not page_is_aso(page)),
                    "visual_radiography_candidate": False,
                }]
                embedded_aso_checklist = compare_aso_exam_checklist(request_details, non_aso_docs)
            attendance_type, attendance_source = extract_attendance_type("\n".join(analysis_pages))
            cpf_selected, cpf_candidates, cpf_reason = select_employee_cpf(analysis_pages, known_cpfs)
            subject_name, subject_reason = extract_subject_name(classification_name, analysis_pages)
            file_hint = "" if upseg_content_mode else filename_person_hint(pdf.name)
            classification_reason = (classification_reason + "; " + cpf_reason).strip("; ")

            if not cpf_selected and subject_name:
                name_matches = find_cpf_by_exact_name(subject_name)
                if not name_matches:
                    name_matches = find_cpfs_by_name_tokens(subject_name)
                if len(name_matches) == 1:
                    cpf_selected = next(iter(name_matches))
                    cpf_candidates = {cpf_selected}
                    identity_reason = "Nome do documento corresponde a um único cadastro Benner"
                elif len(name_matches) > 1:
                    identity_reason = "Nome parcial corresponde a mais de um CPF no Benner; conferir homônimos"

            if cpf_selected and cpf_selected in known_cpfs:
                aliases = get_alias_names(cpf_selected)
                canonical_row = get_collaborator(cpf_selected)
                canonical_name = canonical_row[0] if canonical_row else ""
                possible_names = {n for n in (subject_name, file_hint) if n and len(n.split()) >= 2}
                compatible = any(
                    names_match(n, alias) or name_tokens_compatible(n, alias)
                    for n in possible_names for alias in (aliases | {normalize_text(canonical_name)})
                )
                if not compatible:
                    identity_reason = "CPF localizado no Benner, mas o nome do documento/arquivo não confere com o cadastro"
                    status = "CONFERIR - possível divergência entre CPF e nome do colaborador"
                else:
                    employee, folder_name = get_or_create_local_person("CPF:" + cpf_selected, cpf_selected, canonical_name, "BENNER")
                    identity_reason = identity_reason or "CPF e nome compatíveis com cadastro Benner"
                    cpf = cpf_selected

            elif cpf_selected and cpf_selected not in known_cpfs:
                labeled = extract_labeled_cpfs("\n".join(analysis_pages))
                if cpf_selected not in labeled:
                    identity_reason = "CPF fora do Benner e não apareceu em campo explicitamente rotulado como CPF"
                    status = "CONFERIR - não foi possível confirmar o CPF do novo colaborador"
                elif not subject_name or len(subject_name.split()) < 2:
                    identity_reason = "CPF fora do Benner, mas nome completo não foi identificado"
                    status = "CONFERIR - novo colaborador sem nome completo confirmado"
                else:
                    conflicting = find_cpf_by_exact_name(subject_name)
                    if conflicting and cpf_selected not in conflicting:
                        identity_reason = "Nome coincide com outro CPF do Benner; possível homônimo ou divergência"
                        status = "CONFERIR - conflito entre CPF do documento e nome cadastrado"
                    else:
                        was_new_person = not local_person_exists("CPF:" + cpf_selected)
                        employee, folder_name = get_or_create_local_person(
                            "CPF:" + cpf_selected, cpf_selected, subject_name, "DOCUMENTO_NAO_CADASTRADO_NO_BENNER"
                        )
                        identity_reason = "Novo colaborador: CPF e nome identificados no documento; cadastro local criado"
                        cpf = cpf_selected
                        if was_new_person:
                            new_people += 1

            elif not cpf_selected and not status:
                if subject_name and len(subject_name.split()) >= 2:
                    exact_matches = find_cpf_by_exact_name(subject_name)
                    token_matches = find_cpfs_by_name_tokens(subject_name) if not exact_matches else exact_matches
                    if len(exact_matches) > 1 or len(token_matches) > 1:
                        identity_reason = "Nome completo/parcial corresponde a mais de um CPF no Benner"
                        status = "CONFERIR - possível homônimo; precisa confirmar identidade"
                    elif len(token_matches) == 1:
                        cpf_selected = next(iter(token_matches))
                        canonical_row = get_collaborator(cpf_selected)
                        canonical_name = canonical_row[0] if canonical_row else subject_name
                        aliases = get_alias_names(cpf_selected)
                        compatible = any(
                            names_match(subject_name, alias) or name_tokens_compatible(subject_name, alias)
                            for alias in aliases | {normalize_text(canonical_name)}
                        )
                        if not compatible:
                            identity_reason = "Nome parcial apontou para cadastro Benner, mas faltou compatibilidade"
                            status = "CONFERIR - divergência de nome"
                        else:
                            employee, folder_name = get_or_create_local_person(
                                "CPF:" + cpf_selected, cpf_selected, canonical_name, "BENNER_POR_NOME"
                            )
                            identity_reason = "Sem CPF legível; nome corresponde a um único cadastro Benner"
                            cpf = cpf_selected
                    elif subject_reason.startswith(("Nome identificado em campo próprio", "Nome composto a partir dos campos", "Nome predominante nos cabeçalhos")):
                        person_key = "NOME:" + normalize_text(subject_name)
                        was_new_person = not local_person_exists(person_key)
                        employee, folder_name = get_or_create_local_person(person_key, None, subject_name, "NOME_DOCUMENTO_SEM_CPF")
                        identity_reason = "Colaborador ausente do Benner; identidade local provisória criada pelo nome explícito"
                        if was_new_person:
                            new_people += 1
                    elif file_hint and len(file_hint.split()) >= 2 and set(file_hint.split()).issubset(set(subject_name.split())):
                        person_key = "NOME:" + normalize_text(subject_name)
                        was_new_person = not local_person_exists(person_key)
                        employee, folder_name = get_or_create_local_person(person_key, None, subject_name, "NOME_DOCUMENTO_E_ARQUIVO")
                        identity_reason = "Nome completo do documento confirmado pelo nome do arquivo; cadastro local criado"
                        if was_new_person:
                            new_people += 1
                    else:
                        identity_reason = "Nome encontrado, mas não corresponde a CPF único e não é suficiente para cadastro provisório"
                        status = "CONFERIR - identidade pelo nome não confirmada"
                else:
                    identity_reason = "CPF e nome completo não foram identificados com segurança"
                    status = "CONFERIR - colaborador não identificado"

            if not doc_type and not status:
                status = "CONFERIR - " + classification_reason.split("; CPF escolhido")[0]
            elif doc_type and not status and not employee:
                status = "CONFERIR - identidade do colaborador não confirmada"

            if doc_type and employee and folder_name and not status:
                resolved_folder, folder_reason = resolve_existing_dossier_folder(cpf_selected, employee, folder_name)
                if not resolved_folder:
                    identity_reason = (identity_reason + "; " + folder_reason).strip("; ")
                    status = "CONFERIR - não foi possível validar com segurança a pasta existente"
                else:
                    folder_name = resolved_folder
                    update_local_folder_name(cpf_selected, employee, folder_name)
                    document_date, date_source = extract_document_date(doc_type, analysis_pages)
                    if doc_type == "PRONTUARIO" and aso_pages:
                        aso_candidates = find_aso_page_candidates(pages_text, cpf_selected or cpf, employee)
                        candidate_keys = {
                            (candidate.get("attendance_type", ""), candidate.get("date", ""))
                            for candidate in aso_candidates
                            if candidate.get("attendance_type")
                        }
                        if len(candidate_keys) == 1:
                            attendance_type, candidate_date = next(iter(candidate_keys))
                            if candidate_date:
                                document_date = candidate_date
                                date_source = "Data do ASO identificado dentro do prontuário"
                        elif len(candidate_keys) > 1:
                            status = "CONFERIR - o prontuário contém ASOs de atendimentos diferentes; separar manualmente"
                            embedded_aso_checklist = {
                                "state": "inconclusivo", "requested": [], "found": [], "missing": [],
                                "uncertain": ["O PDF contém ASOs de mais de um atendimento; a comparação de exames não pode ser atribuída a um único atendimento."],
                                "summary": "Separar os atendimentos antes de confiar no checklist.",
                            }
                    if doc_type == "ASO" and not attendance_type:
                        attendance_type, attendance_source = extract_attendance_type("\n".join(analysis_pages))
                    if doc_type in {"ASO", "PRONTUARIO"} and not attendance_type and not status:
                        status = "CONFERIR - tipo de atendimento não identificado com segurança no ASO/prontuário"
                    if not status:
                        employee_root = DOSSIER_DIR / safe_filename(folder_name)
                        if attendance_type:
                            document_folder = attendance_folder_path(employee_root, attendance_type, document_date)
                        elif doc_type in {"ASO", "PRONTUARIO"}:
                            document_folder = attendance_folder_path(employee_root, "ATENDIMENTO NÃO IDENTIFICADO", document_date)
                        else:
                            document_folder = employee_root
                        output_path = str(document_folder /
                                          f"{safe_filename(doc_type)} - {safe_filename(folder_name)} - {document_date}.pdf")
                        status = "PRONTO PARA MOVIMENTAR APÓS CONFIRMAÇÃO"
                        ready += 1

        except Exception as exc:
            status = f"CONFERIR - falha na leitura/OCR ({exc})"

        if status.startswith("CONFERIR"):
            review += 1

        manual_is_aso = bool(
            doc_type == "ASO"
            or (aso_pages == 1 and not exam_keys and not clinical_form)
        )
        manual_aso_text = (
            "\n".join(page for page in pages_text if page_is_aso(page))
            or "\n".join(pages_text)
        ) if manual_is_aso else ""
        manual_requested_exam_details = (
            extract_aso_requested_exam_details(manual_aso_text)
            if manual_is_aso else
            {"available": False, "reliable": False, "state": "sem_lista", "keys": set(),
             "unmapped": [], "labels": [], "reason": "Documento não é um ASO isolado."}
        )
        manual_date = document_date
        manual_date_source = date_source
        if manual_is_aso and not manual_date and analysis_pages:
            manual_date, manual_date_source = extract_document_date("ASO", analysis_pages)
        manual_checklist_exam_keys = _detect_checklist_exam_keys("\n".join(analysis_pages)) if analysis_pages else set()
        manual_visual_radiography_candidate = bool(
            not exam_keys and not clinical_form and analysis_pages
            and _is_portal_radiograph_image_pdf(pdf, analysis_pages)
        )

        row = {
            "Arquivo original": pdf.name,
            "Tipo identificado": doc_type or ("ASO (identificação parcial)" if manual_is_aso else ""),
            "Tipo de atendimento": attendance_type or "não identificado",
            "Origem do tipo de atendimento": attendance_source,
            "Critério de classificação": classification_reason,
            "Tipos de exames detectados": exam_types_text,
            "Exames marcados no ASO": "; ".join(embedded_aso_checklist.get("requested", [])) if embedded_aso_checklist else "",
            "Exames localizados nos PDFs associados": "; ".join(embedded_aso_checklist.get("found", [])) if embedded_aso_checklist else "",
            "Exames não localizados": "; ".join(embedded_aso_checklist.get("missing", [])) if embedded_aso_checklist else "",
            "Correspondências para conferência": "; ".join(embedded_aso_checklist.get("uncertain", [])) if embedded_aso_checklist else "",
            "Status da conferência de exames": (
                "ALERTA — exame(s) marcado(s) no ASO não localizado(s) nos PDFs associados" if embedded_aso_checklist and embedded_aso_checklist.get("state") == "faltando"
                else "CONFERIR — não foi possível confirmar todas as correspondências" if embedded_aso_checklist and embedded_aso_checklist.get("state") == "inconclusivo"
                else "COMPLETO — exames marcados no ASO localizados" if embedded_aso_checklist and embedded_aso_checklist.get("state") == "completo"
                else embedded_aso_checklist.get("summary", "") if embedded_aso_checklist else ""
            ),
            "Páginas analisadas": page_count,
            "Páginas com ASO": aso_pages,
            "ASO no prontuário": ", ".join(str(c["page_number"]) for c in aso_candidates) if aso_candidates else
                ("Detectado, mas nome/CPF da página não pôde ser validado" if aso_pages else "Não detectado"),
            "ASO separado": "Aguardando escolha" if aso_candidates else "Não aplicável",
            "Destino do ASO separado": "",
            "Erro ao separar ASO": "",
            "Colaborador": employee,
            "CPF mascarado": mask_cpf(cpf) if cpf else "não identificado",
            "Identificação": identity_reason,
            "Data no nome": document_date,
            "Origem da data": date_source,
            "Método de leitura": read_method,
            "Resultado": status,
            "Destino final": output_path,
        }
        results.append(row)
        items.append({
            "source": str(pdf), "ready": bool(status.startswith("PRONTO PARA MOVIMENTAR")),
            "folder_name": folder_name, "doc_type": doc_type, "employee": employee, "date": document_date,
            "attendance_type": attendance_type, "attendance_source": attendance_source,
            "row_index": len(results) - 1, "sha256": sha, "aso_candidates": aso_candidates, "extract_aso_pages": [],
            "exam_checklist": embedded_aso_checklist,
            "manual_is_aso": manual_is_aso,
            "manual_name": subject_name or "",
            "manual_cpf": cpf_selected or cpf or "",
            "manual_birth_date": _content_birth_date("\n".join(analysis_pages)) if analysis_pages else "",
            "manual_date": manual_date or "",
            "manual_date_source": manual_date_source or "",
            "manual_attendance_type": attendance_type or "",
            "manual_requested_exam_details": manual_requested_exam_details,
            "manual_exam_keys": set(exam_keys),
            "manual_checklist_exam_keys": set(manual_checklist_exam_keys),
            "manual_clinical_form": bool(clinical_form),
            "manual_visual_radiography_candidate": manual_visual_radiography_candidate,
        })
        if progress_callback:
            progress_callback(global_index / max(1, total_files) * 0.65,
                              f"Análise concluída {global_index}/{total_files} — {pdf.name}")

    duplicate_count = sum(int(row.get("Duplicados não incluídos", 0) or 0) for row in upseg_results)
    ready_upseg_items = [item for item in upseg_items if item.get("ready")]
    upseg_source_count = sum(item.get("source_count", 0) for item in ready_upseg_items)
    checklist_items = [item for item in items if item.get("exam_checklist") and item["exam_checklist"].get("state") not in {"sem_lista", "nenhum_marcado"}]
    checklist_alert_items = [item for item in checklist_items if item["exam_checklist"].get("state") in {"faltando", "inconclusivo"}]
    return {
        "total": len(files), "ready": ready, "review": review, "new_people": new_people,
        "items": items, "results": results,
        "upseg_group_count": len(ready_upseg_items),
        "upseg_pending_count": len(upseg_items) - len(ready_upseg_items),
        "upseg_pdf_count": upseg_source_count,
        "upseg_duplicate_count": duplicate_count,
        "exam_checklist_count": len(checklist_items),
        "exam_checklist_alert_count": len(checklist_alert_items),
    }

def analyze_pending_complement(aso_paths: list[Path], progress_callback=None) -> dict:
    """Relaciona ASOs recém-chegados somente com PDFs já guardados em PENDENTES_CONFERENCIA.

    Os documentos pendentes são indexados uma vez. Nas próximas complementações, o app
    reutiliza metadados compactos do SQLite e não executa nova extração de texto/OCR desses PDFs.
    Apenas os novos ASOs selecionados são lidos novamente.
    """
    init_db()
    PENDING_DIR.mkdir(parents=True, exist_ok=True)
    ENTRY_DIR.mkdir(parents=True, exist_ok=True)
    pending_files = sorted(p.resolve() for p in PENDING_DIR.iterdir() if p.is_file() and p.suffix.lower() == ".pdf")
    selected_asos = []
    entry_resolved = ENTRY_DIR.resolve()
    for raw in aso_paths:
        path = Path(raw).resolve()
        if path.parent != entry_resolved:
            raise ValueError(
                "Os ASOs selecionados precisam estar diretamente na pasta ENTRADAS DOCUMENTOS.\n\n"
                f"Arquivo fora da Entrada: {path.name}"
            )
        if path.suffix.lower() != ".pdf" or not path.is_file():
            raise ValueError(f"Arquivo ASO inválido ou inexistente: {path}")
        selected_asos.append(path)
    selected_asos = list(dict.fromkeys(selected_asos))
    if not selected_asos:
        return {"total": 0, "ready": 0, "review": 0, "items": [], "results": [],
                "complement_mode": True, "reason": "Nenhum ASO foi selecionado."}
    if not pending_files:
        return {"total": len(selected_asos), "ready": 0, "review": 0, "items": [], "results": [],
                "complement_mode": True, "selected_asos": len(selected_asos), "pending_total": 0,
                "reason": "A pasta PENDENTES_CONFERENCIA não contém PDFs para consultar."}

    cached_info, reused_count, first_index_count = load_pending_document_index(pending_files)
    if progress_callback:
        progress_callback(0.03, f"Pendências: {reused_count} já indexadas; {first_index_count} serão lidas nesta primeira consulta.")

    known_cpfs = get_known_cpf_set()
    all_paths = pending_files + selected_asos
    selected_keys = {str(path) for path in selected_asos}
    built = build_upseg_groups(
        all_paths, known_cpfs, progress_callback=progress_callback,
        preloaded_document_info=cached_info, anchor_paths=selected_keys, complement_mode=True,
    )
    built_items, _consumed, _ready_count, _review_count, new_people, built_results, _content_cache, document_info = built

    # Guarda metadados somente dos PDFs pendentes existentes. O texto integral do laudo
    # não é persistido no banco compartilhado.
    saved_index_count = save_pending_document_index(pending_files, document_info)

    selected_set = {str(p) for p in selected_asos}
    ready_items = []
    ready_results = []
    matched_aso_paths = set()
    rejected_group_count = 0
    rejected_rows = {}
    for item in built_items:
        if not item.get("is_upseg_group"):
            continue
        aso_source = str(item.get("aso_source") or "")
        if aso_source not in selected_set:
            continue
        matched_aso_paths.add(aso_source)
        if not item.get("ready") and not item.get("can_be_ready_after_date_review"):
            rejected_group_count += 1
            rejected_rows[aso_source] = dict(built_results[item["row_index"]])
            continue
        source_files = {str(Path(v).resolve()) for v in item.get("source_files", [])}
        allowed_files = {str(Path(v).resolve()) for v in (pending_files + selected_asos)}
        if not source_files.issubset(allowed_files):
            rejected_group_count += 1
            rejected_rows[aso_source] = dict(built_results[item["row_index"]])
            continue
        row = dict(built_results[item["row_index"]])
        row["Modo de processamento"] = "COMPLEMENTAÇÃO — ASO novo associado a documentos indexados em PENDENTES_CONFERENCIA"
        row["Documentos pendentes reutilizados sem nova extração/OCR"] = reused_count
        row["Documentos pendentes que precisaram de leitura nesta consulta"] = first_index_count
        cloned_item = dict(item)
        cloned_item["row_index"] = len(ready_results)
        ready_items.append(cloned_item)
        ready_results.append(row)

    # Mantém um registro de cada ASO selecionado, inclusive quando não houve associação.
    # Essas linhas são apenas informativas: não correspondem a itens de movimentação.
    report_results = list(ready_results)
    ready_aso_paths = {str(item.get("aso_source") or "") for item in ready_items}
    for aso_path in selected_asos:
        key = str(aso_path)
        if key in ready_aso_paths:
            continue
        if key in rejected_rows:
            row = dict(rejected_rows[key])
            original_reason = row.get("Resultado", "Grupo não passou nos critérios de segurança")
            row["Resultado"] = "MANTIDO NAS PASTAS DE ORIGEM — " + str(original_reason)
            row["Destino final"] = "ASO permanece em ENTRADAS DOCUMENTOS; laudos permanecem em PENDENTES_CONFERENCIA"
        else:
            info = document_info.get(key, {})
            row = {
                "Arquivo original": aso_path.name,
                "Arquivos originais do pacote": aso_path.name,
                "Tipo identificado": "ASO PARA COMPLEMENTAÇÃO",
                "Tipo de atendimento": info.get("attendance_type") or "NÃO CONFIRMADO",
                "Colaborador": info.get("name") or "NÃO IDENTIFICADO",
                "CPF mascarado": mask_cpf(info.get("cpf")) if info.get("cpf") else "não identificado",
                "Data no nome": info.get("date") or "não identificada",
                "Resultado": "SEM ASSOCIAÇÃO SEGURA — ASO mantido na Entrada; nenhum laudo foi movimentado",
                "Destino final": "ASO permanece em ENTRADAS DOCUMENTOS; PDFs continuam em PENDENTES_CONFERENCIA",
            }
        row["Modo de processamento"] = "TENTATIVA DE COMPLEMENTAÇÃO — sem movimentação para este ASO"
        row["Documentos pendentes reutilizados sem nova extração/OCR"] = reused_count
        row["Documentos pendentes que precisaram de leitura nesta consulta"] = first_index_count
        report_results.append(row)

    report_path = None
    if not ready_items:
        REPORT_DIR.mkdir(parents=True, exist_ok=True)
        report_path = REPORT_DIR / f"RELATORIO_COMPLEMENTACAO_{datetime.now().strftime('%Y%m%d_%H%M%S_%f')}.csv"
        with report_path.open("w", newline="", encoding="utf-8-sig") as f:
            fields = list(dict.fromkeys(k for row in report_results for k in row.keys()))
            writer = csv.DictWriter(f, fieldnames=fields, delimiter=";", extrasaction="ignore")
            if report_results:
                writer.writeheader()
                writer.writerows(report_results)

    return {
        "total": len(all_paths),
        "ready": len(ready_items),
        "review": 0,
        "new_people": new_people,
        "items": ready_items,
        "results": report_results,
        "analysis_report": report_path,
        "upseg_group_count": len(ready_items),
        "upseg_pdf_count": sum(item.get("source_count", 0) for item in ready_items),
        "upseg_duplicate_count": sum(len(item.get("duplicate_sources", [])) for item in ready_items),
        "exam_checklist_count": sum(1 for item in ready_items if item.get("exam_checklist")),
        "exam_checklist_alert_count": sum(
            1 for item in ready_items
            if item.get("exam_checklist", {}).get("state") in {"faltando", "inconclusivo"}
        ),
        "complement_mode": True,
        "selected_asos": len(selected_asos),
        "matched_asos": len(matched_aso_paths),
        "unmatched_asos": len(selected_set - matched_aso_paths),
        "pending_total": len(pending_files),
        "pending_cache_reused": reused_count,
        "pending_indexed_now": first_index_count,
        "pending_first_index_count": first_index_count,
        "pending_index_records_saved": saved_index_count,
        "rejected_group_count": rejected_group_count,
        "reason": ("" if ready_items else
                   (f"{rejected_group_count} grupo(s) tiveram uma possível associação, mas não passaram por todos os critérios de segurança. "
                    "Eles permanecem nas pastas atuais; confira nome, CPF, data e tipo de atendimento antes de tentar novamente."
                    if rejected_group_count else
                    "Nenhum pacote pôde ser associado com segurança aos ASOs selecionados.")),
    }

def execute_movement_plan(analysis: dict, progress_callback=None) -> dict:
    """Executa somente após confirmação: move reconhecidos e separa pendentes."""
    init_db()
    output_root = DOSSIER_DIR
    PENDING_DIR.mkdir(parents=True, exist_ok=True)
    moved = 0
    pending_moved = 0
    move_errors = 0
    aso_copies = 0
    aso_copy_errors = 0
    items = analysis.get("items", [])
    results = analysis.get("results", [])
    total = max(1, len(items))

    unresolved = [
        item for item in items
        if not item.get("ready")
        and item.get("manual_attached_to") is None
        and not item.get("manual_excluded")
    ]
    if unresolved:
        raise RuntimeError(
            f"Existem {len(unresolved)} item(ns) sem decisão na Central de Conferência. "
            "Associe, confirme manualmente ou exclua cada item antes da movimentação."
        )

    with db_connect() as con:
        con.execute("""CREATE TABLE IF NOT EXISTS movement_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            sha256 TEXT NOT NULL,
            original_name TEXT NOT NULL,
            destination_path TEXT NOT NULL,
            action TEXT NOT NULL,
            moved_at TEXT NOT NULL
        )""")

    clinic_groups_created = 0
    clinic_source_pdfs_removed = 0
    clinic_duplicates_skipped = 0
    manual_excluded = 0
    for idx, item in enumerate(items, start=1):
        row = results[item["row_index"]]

        # Excluir retira apenas a cópia enviada nesta sessão do lote.
        # O original que permanece no computador do usuário não é afetado.
        if item.get("manual_excluded"):
            raw_paths = item.get("manual_excluded_files") or item.get("source_files", [])
            if not raw_paths and item.get("source"):
                raw_paths = [item["source"]]
            for raw_path in set(str(value) for value in raw_paths):
                path = Path(raw_path).resolve()
                allowed_roots = [ENTRY_DIR.resolve(), PENDING_DIR.resolve()]
                if any(path == root or root in path.parents for root in allowed_roots):
                    path.unlink(missing_ok=True)
            row["Resultado"] = "EXCLUÍDO MANUALMENTE DO LOTE — arquivo não incluído nos dossiês"
            row["Destino final"] = "Excluído na Central de Conferência"
            manual_excluded += 1
            if progress_callback:
                progress_callback(
                    0.65 + (idx / total) * 0.35,
                    f"Item excluído manualmente — {item.get('display_name') or row.get('Arquivo original', 'PDF')}",
                )
            continue

        # Um PDF anexado manualmente já será incorporado ao pacote de destino.
        # Não o mova novamente como item isolado nem o envie para pendências.
        if item.get("manual_attached_to") is not None:
            if progress_callback:
                progress_callback(0.65 + (idx / total) * 0.35,
                                  f"Documento anexado manualmente — {item.get('manual_attachment_note', {}).get('filename', 'PDF')}")
            continue
        if item.get("is_upseg_group"):
            try:
                if item["ready"]:
                    clinic_result = execute_upseg_group(item, row, output_root, progress_callback)
                    moved += 1  # Um pacote consolidado no dossiê.
                    clinic_groups_created += 1
                    moved += 1  # ASO e prontuário são dois documentos finais.
                    clinic_source_pdfs_removed += clinic_result.get("sources_removed", 0)
                    clinic_duplicates_skipped += len(item.get("duplicate_sources", []))
                else:
                    pending_paths = move_upseg_group_to_pending(item)
                    row["Resultado"] = "PACOTE UPSEG PENDENTE — fontes preservadas em PENDENTES_CONFERENCIA"
                    row["Destino final"] = " | ".join(pending_paths)
                    pending_moved += len(pending_paths)
                if progress_callback:
                    progress_callback(0.65 + (idx / total) * 0.35,
                                      f"Pacote UPSEG {idx}/{len(items)} concluído — {item.get('employee') or 'identidade pendente'}")
            except Exception as exc:
                row["Resultado"] = f"FALHA NO PACOTE UPSEG — originais preservados na Entrada ({exc})"
                move_errors += 1
            continue

        source = Path(item["source"])
        try:
            if item["ready"]:
                employee_root = output_root / safe_filename(item["folder_name"])
                attendance_type = item.get("attendance_type", "")
                if attendance_type:
                    employee_folder = attendance_folder_path(employee_root, attendance_type, item["date"])
                elif item.get("doc_type") in {"ASO", "PRONTUARIO"}:
                    employee_folder = attendance_folder_path(employee_root, "ATENDIMENTO NÃO IDENTIFICADO", item["date"])
                else:
                    employee_folder = employee_root
                destination = make_nonconflicting_dated_path(
                    employee_folder, item["doc_type"], item["folder_name"], item["date"]
                )
                destination = move_file_verified(source, destination, item.get("sha256"))
                base_result = "MOVIDO PARA DOSSIÊ OFICIAL"
                apply_checklist_movement_result(item, row, base_result)
                row["Destino final"] = str(destination)
                moved += 1
                action = "DOSSIÊ_OFICIAL"

                # Quando o prontuário contém ASO, cria uma cópia independente opcional.
                # O PDF completo já está preservado no destino e nunca é recortado ou alterado.
                selected_aso_pages = item.get("extract_aso_pages", []) if item.get("doc_type") == "PRONTUARIO" else []
                if item.get("aso_candidates"):
                    if selected_aso_pages:
                        created_paths = []
                        extraction_errors = []
                        for candidate in selected_aso_pages:
                            if progress_callback:
                                progress_callback(
                                    0.65 + ((idx - 1) / total) * 0.35,
                                    f"Separando ASO — página {candidate['page_number']} de {source.name}"
                                )
                            try:
                                aso_destination = create_aso_page_copy(
                                    destination,
                                    employee_folder,
                                    item["folder_name"],
                                    candidate["date"],
                                    candidate["page_index"],
                                )
                                created_paths.append(str(aso_destination))
                                aso_copies += 1
                                with db_connect() as con:
                                    con.execute(
                                        "INSERT INTO movement_log(sha256,original_name,destination_path,action,moved_at) VALUES(?,?,?,?,?)",
                                        (file_sha256(aso_destination),
                                         f"{destination.name} [página {candidate['page_number']}]",
                                         str(aso_destination), "ASO_EXTRAIDO", datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
                                    )
                                    con.commit()
                            except Exception as aso_exc:
                                aso_copy_errors += 1
                                extraction_errors.append(f"Página {candidate['page_number']}: {aso_exc}")
                        row["ASO separado"] = f"SIM — {len(created_paths)} cópia(s) criada(s)" if created_paths else "Falha ao criar cópia"
                        row["Destino do ASO separado"] = " | ".join(created_paths)
                        row["Erro ao separar ASO"] = " | ".join(extraction_errors)
                    else:
                        row["ASO separado"] = "NÃO — mantido somente dentro do prontuário"
            else:
                destination = unique_original_name_path(PENDING_DIR, source.name)
                destination = move_file_verified(source, destination, item.get("sha256"))
                row["Resultado"] = "PENDENTE - MOVIDO PARA PENDENTES_CONFERENCIA"
                row["Destino final"] = str(destination)
                pending_moved += 1
                action = "PENDENTE_CONFERENCIA"

            with db_connect() as con:
                con.execute(
                    "INSERT INTO movement_log(sha256,original_name,destination_path,action,moved_at) VALUES(?,?,?,?,?)",
                    (item["sha256"], source.name, str(destination), action,
                     datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
                )
                con.commit()
        except Exception as exc:
            row["Resultado"] = f"FALHA AO MOVIMENTAR - original preservado na entrada ({exc})"
            move_errors += 1

        if progress_callback:
            progress_callback(0.65 + (idx / total) * 0.35,
                              f"Movimentando {idx}/{len(items)} — {source.name}")

    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    report_path = REPORT_DIR / f"RELATORIO_MOVIMENTACAO_{datetime.now().strftime('%Y%m%d_%H%M%S_%f')}.csv"
    with report_path.open("w", newline="", encoding="utf-8-sig") as f:
        all_fields = list(dict.fromkeys(key for result_row in results for key in result_row.keys()))
        writer = csv.DictWriter(f, fieldnames=all_fields, delimiter=";", extrasaction="ignore")
        if results:
            writer.writeheader()
            writer.writerows(results)

    remaining = len([p for p in ENTRY_DIR.iterdir() if p.is_file() and p.suffix.lower() == ".pdf"])
    checklist_alert_rows = [
        row for row in results
        if row.get("Situação do dossiê") == "MOVIMENTADO COM RESSALVAS"
    ]
    checklist_missing_groups = sum(
        1 for row in checklist_alert_rows
        if "EXAMES NÃO LOCALIZADOS" in str(row.get("Situação do checklist após movimentação", ""))
    )
    checklist_inconclusive_groups = sum(
        1 for row in checklist_alert_rows
        if "INCONCLUSIVO" in str(row.get("Situação do checklist após movimentação", ""))
    )
    checklist_alerts = [
        {
            "employee": row.get("Colaborador", ""),
            "attendance_type": row.get("Tipo de atendimento", ""),
            "date": row.get("Data no nome", ""),
            "dossier_status": row.get("Situação do dossiê", ""),
            "checklist_status": row.get("Situação do checklist após movimentação", ""),
            "missing": row.get("Exames não localizados no momento da movimentação", ""),
            "uncertain": row.get("Correspondências inconclusivas no momento da movimentação", ""),
        }
        for row in checklist_alert_rows
    ]
    return {
        "total": analysis.get("total", 0), "moved": moved, "pending_moved": pending_moved,
        "move_errors": move_errors, "new_people": analysis.get("new_people", 0),
        "manual_excluded": manual_excluded,
        "checklist_warning_groups": len(checklist_alert_rows),
        "checklist_missing_groups": checklist_missing_groups,
        "checklist_inconclusive_groups": checklist_inconclusive_groups,
        "checklist_alerts": checklist_alerts,
        "aso_copies": aso_copies, "aso_copy_errors": aso_copy_errors,
        "clinic_groups_created": clinic_groups_created,
        "clinic_source_pdfs_removed": clinic_source_pdfs_removed,
        "clinic_duplicates_skipped": clinic_duplicates_skipped,
        "report": report_path, "remaining": remaining,
        "complement_mode": bool(analysis.get("complement_mode")),
        "unmatched_asos": int(analysis.get("unmatched_asos", 0) or 0),
        "rejected_group_count": int(analysis.get("rejected_group_count", 0) or 0),
    }


def configure_workspace(workspace: str | Path) -> None:
    """Configure v1.27 engine paths inside an isolated workspace."""
    root = Path(workspace).resolve()
    dossier = root / "DOSSIÊ COLABORADORES"
    entry = root / "ENTRADAS DOCUMENTOS"
    app_root = root / "CONTROLE"
    apply_config({"dossier_dir": str(dossier), "entry_dir": str(entry), "app_root": str(app_root)})
    for folder in (DOSSIER_DIR, ENTRY_DIR, APP_ROOT, DATA_DIR, REPORT_DIR, PENDING_DIR):
        folder.mkdir(parents=True, exist_ok=True)
    init_db()
