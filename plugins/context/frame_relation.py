from __future__ import annotations

import hashlib
import os
import re
from typing import Any
from urllib.parse import urlparse

import chromadb
from openai import OpenAI
import lib_llm_ext

CHROMA_DB_PATH = os.environ.get("CHROMA_DB_PATH", "./chroma_db")
FRAME_SKETCH_COLLECTION_BASE = os.environ.get("FRAME_SKETCH_COLLECTION", "cfv2_frame_sketches")
FRAME_EMBED_MODEL = os.environ.get("FRAME_EMBED_MODEL", "text-embedding-3-large")

_chroma_client = None
_collections: dict[str, Any] = {}
_openai_client = None
_local_embedding_ready = False


def _provider_name(provider: Any) -> str:
    p = str(provider or "OpenAI").strip().strip('"')
    p = re.sub(r"[^A-Za-z0-9_\-]", "", p)
    return p or "OpenAI"


def _collection_name(provider: str) -> str:
    # Separate collections prevent dimension conflicts between OpenAI and Local embeddings.
    return f"{FRAME_SKETCH_COLLECTION_BASE}_{provider.lower()}"[:63]


def _get_collection(provider: str):
    global _chroma_client, _collections
    provider = _provider_name(provider)
    name = _collection_name(provider)
    if name not in _collections:
        if _chroma_client is None:
            _chroma_client = chromadb.PersistentClient(path=CHROMA_DB_PATH)
        _collections[name] = _chroma_client.get_or_create_collection(
            name=name,
            embedding_function=None,
        )
    return _collections[name]


def _get_openai_client():
    global _openai_client
    if _openai_client is None:
        _openai_client = OpenAI()
    return _openai_client


# -----------------------------------------------------------------------------
# S-expression helpers
# -----------------------------------------------------------------------------

def _balanced_end(s: str, start: int) -> int:
    depth = 0
    in_string = False
    escaped = False
    for i in range(start, len(s)):
        ch = s[i]
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return i + 1
    return len(s)


def _find_exprs_with_head(s: str, head: str) -> list[str]:
    out: list[str] = []
    needle = f"({head}"
    i = 0
    while True:
        i = s.find(needle, i)
        if i < 0:
            break
        after = i + len(needle)
        if after < len(s) and not s[after].isspace() and s[after] != ")":
            i = after
            continue
        end = _balanced_end(s, i)
        out.append(s[i:end])
        i = end
    return out


def _field(expr: str, name: str, default: str = "") -> str:
    needle = f"({name}"
    i = 0
    while True:
        i = expr.find(needle, i)
        if i < 0:
            return default
        after = i + len(needle)
        if after < len(expr) and not expr[after].isspace() and expr[after] != ")":
            i = after
            continue
        end = _balanced_end(expr, i)
        inner = expr[i + 1:end - 1].strip()
        if inner == name:
            return default
        return inner[len(name):].strip()


def _first_field(expr: str, names: list[str], default: str = "") -> str:
    for name in names:
        value = _field(expr, name, "")
        if value not in ("", "()"):
            return value
    return default


def _strip_outer_quotes(x: Any) -> str:
    s = "" if x is None else str(x).strip()
    if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        return s[1:-1]
    return s


def _unquote_sexpr(value: Any) -> str:
    """Decode a quoted MeTTa/Python bridge string, including escaped quotes."""
    text = str(value or "").strip()
    if len(text) >= 2 and text[0] == '"' and text[-1] == '"':
        try:
            import json
            return str(json.loads(text))
        except (TypeError, ValueError):
            return _strip_outer_quotes(text).replace('\\"', '"').replace('\\\\', '\\')
    return text


def _compact(x: Any, limit: int = 900) -> str:
    s = _strip_outer_quotes(x)
    s = re.sub(r"\s+", " ", s).strip()
    return s if len(s) <= limit else s[:limit - 16] + "...<truncated>"


def _owner_id(value: Any) -> str:
    owner = _compact(value, 128)
    return "" if owner in {"", "()"} else owner


def _sym(x: Any, default: str = "UNKNOWN") -> str:
    s = _strip_outer_quotes(x)
    s = re.sub(r"[^A-Za-z0-9_\-:.]", "", s)
    return s or default


def _quote(x: Any) -> str:
    s = "" if x is None else str(x)
    s = re.sub(r"\s+", " ", s).strip()
    s = s.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{s}"'


def _float(x: Any, default: float = 0.0) -> float:
    try:
        return float(_strip_outer_quotes(x))
    except Exception:
        return default


def _hash_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# -----------------------------------------------------------------------------
# Frame parsing/document creation
# -----------------------------------------------------------------------------

def _parse_frame_sketches(compact_frames_repr: str) -> list[dict[str, Any]]:
    """
    Accepts compact Frame atoms, not FrameSketch atoms.

    Expected:
    ((Frame (frameID FrameA) (parentID ParentA) (status Active)
            (priority 1.0) (deliverable "goal") (results "summary")) ...)
    """
    frames: list[dict[str, Any]] = []
    for expr in _find_exprs_with_head(str(compact_frames_repr), "Frame"):
        frame_id = _first_field(expr, ["frameID", "FrameID"], "")
        if frame_id in ("", "()"):
            continue
        frames.append({
            "frameID": _sym(frame_id),
            "parentID": _sym(_first_field(expr, ["parentID", "parent-frameID"], "")),
            "status": _sym(_first_field(expr, ["status"], "")),
            "priority": _float(_first_field(expr, ["priority"], "0.0")),
            "goal": _compact(_first_field(
                expr, ["goal", "deliverable", "deliverables"], ""), 900),
            "deliverable": _compact(_first_field(expr, ["deliverable", "deliverables"], ""), 900),
            "results": _compact(_first_field(expr, ["results"], ""), 900),
            "source": _sym(_first_field(expr, ["source"], "")),
            "mode": _sym(_first_field(expr, ["mode", "frame-mode"], "")),
            "dependencies": _first_field(expr, ["dependencies"], "()"),
            "goalID": _sym(_first_field(expr, ["goalID", "goal-id"], ""), default=""),
            "intent": _sym(_first_field(expr, ["intent"], ""), default=""),
            "outcome": _compact(_first_field(expr, ["outcome"], ""), 900),
            "scope": _compact(_first_field(expr, ["scope"], ""), 900),
            "entities": _first_field(expr, ["entities"], "()"),
            "projectID": _sym(_first_field(expr, ["projectID", "project-id"], ""), default=""),
            "parentGoalID": _sym(_first_field(expr, ["parentGoalID", "parent-goalID"], ""), default=""),
            "continuationOfGoalID": _sym(
                _first_field(expr, ["continuationOfGoalID", "continuation-of-goalID"], ""),
                default="",
            ),
            "ownerID": _owner_id(_first_field(expr, ["ownerID", "owner-id"], "")),
        })

    # Persistent frames keep their structured Goal in the goal namespace. The
    # MeTTa caller passes that Goal atom beside its Frame atom for indexing.
    goal_by_frame: dict[str, dict[str, Any]] = {}
    for expr in _find_exprs_with_head(str(compact_frames_repr), "Goal"):
        frame_id = _sym(_first_field(expr, ["frameID"], ""), default="")
        if not frame_id:
            continue
        goal_by_frame[frame_id] = {
            "goalID": _sym(_first_field(expr, ["goalID", "goal-id"], ""), default=""),
            "intent": _sym(_first_field(expr, ["intent"], ""), default=""),
            "outcome": _compact(_first_field(expr, ["outcome"], ""), 900),
            "scope": _compact(_first_field(expr, ["scope"], ""), 900),
            "entities": _first_field(expr, ["entities"], "()"),
            "projectID": _sym(_first_field(expr, ["projectID", "project-id"], ""), default=""),
            "parentGoalID": _sym(_first_field(expr, ["parentGoalID", "parent-goalID"], ""), default=""),
            "continuationOfGoalID": _sym(
                _first_field(expr, ["continuationOfGoalID", "continuation-of-goalID"], ""),
                default="",
            ),
            "dependencies": _first_field(expr, ["dependencies"], "()"),
            "ownerID": _owner_id(_first_field(expr, ["ownerID", "owner-id"], "")),
        }
    for expr in _find_exprs_with_head(str(compact_frames_repr), "GoalSpec"):
        frame_id = _sym(_first_field(expr, ["frameID"], ""), default="")
        if frame_id:
            goal_by_frame[frame_id] = _parse_goal_spec(expr)

    for frame in frames:
        frame.update({key: value for key, value in goal_by_frame.get(frame["frameID"], {}).items() if value})
    return frames


def cfv2_extract_goal_baseline(message_repr: str, workspace_repr: str = "", channel_repr: str = "") -> str:
    """MeTTa bridge for deterministic, message-local goal extraction."""
    message = _unquote_sexpr(message_repr)
    workspace = _strip_outer_quotes(workspace_repr)
    channel = _strip_outer_quotes(channel_repr)
    return _goal_spec_to_sexpr(_extract_goal_baseline(message, workspace, channel))


def _goal_spec_to_sexpr(spec: dict[str, Any]) -> str:
    return (
        "(GoalSpec "
        f"(intent {spec['intent']}) "
        f"(outcome {_quote(spec['outcome'])}) "
        f"(scope {_quote(spec['scope'])}) "
        f"(entities ({' '.join(_quote(entity) for entity in spec['entities'])})) "
        f"(projectID {_quote(spec['projectID'])}) "
        f"(parentGoalID {spec['parentGoalID'] or '()'}) "
        f"(continuationOfGoalID {spec['continuationOfGoalID'] or '()'}) "
        f"(dependencies ({' '.join(spec['dependencies'])})))"
    )


def _frame_document(frame: dict[str, Any]) -> str:
    # This exact text is embedded and stored.
    return (
        f"(Frame "
        f"(frameID {frame['frameID']}) "
        f"(parentID {frame['parentID']}) "
        f"(status {frame['status']}) "
        f"(priority {frame['priority']}) "
        f"(deliverable {frame['deliverable']}) "
        f"(intent {frame['intent']}) "
        f"(outcome {_quote(frame['outcome'])}) "
        f"(scope {_quote(frame['scope'])}) "
        f"(entities {frame['entities']}) "
        f"(projectID {frame['projectID']}) "
        f"(goalID {frame['goalID']}) "
        f"(parentGoalID {frame['parentGoalID']}) "
        f"(continuationOfGoalID {frame['continuationOfGoalID']}) "
        f"(dependencies {frame['dependencies']}) "
        f"(results {frame['results']}))"
    )


def _frame_metadata(frame: dict[str, Any], provider: str, content_hash: str) -> dict[str, Any]:
    return {
        "frameID": frame["frameID"],
        "parentID": frame["parentID"],
        "status": frame["status"],
        "priority": float(frame["priority"]),
        "source": frame["source"],
        "mode": frame["mode"],
        "goalID": frame["goalID"],
        "intent": frame["intent"],
        "outcome": frame["outcome"],
        "scope": frame["scope"],
        "entities": frame["entities"],
        "projectID": frame["projectID"],
        "parentGoalID": frame["parentGoalID"],
        "continuationOfGoalID": frame["continuationOfGoalID"],
        "dependencies": frame["dependencies"],
        "ownerID": frame.get("ownerID", ""),
        "embeddingProvider": provider,
        "contentHash": content_hash,
    }


def _extract_goal_baseline(message: str, workspace: str = "", channel: str = "") -> dict[str, Any]:
    """Create a deterministic goal spec from message-local evidence only.

    This intentionally does not infer parent, continuation, or dependency IDs;
    those fields are decisions/arguments owned by the composer.
    """
    text = _compact(message, 900)
    lowered = text.casefold()
    if re.search(r"\b(fix|debug|error|bug|fail|traceback|exception)\b", lowered):
        intent = "debug"
    elif re.search(r"\b(implement|build|create|add|develop|write|make)\b", lowered):
        intent = "implement"
    elif re.search(r"\b(update|change|edit|modify|refactor|replace)\b", lowered):
        intent = "modify"
    elif re.search(r"\b(what|why|how|when|where|who|which|explain|tell me)\b", lowered):
        intent = "question"
    else:
        intent = "Unspecified"

    urls = re.findall(r"https?://[^\s<>\"']+", text)
    paths = re.findall(r"(?<![:/])(?:~?/|\.\.?/)[A-Za-z0-9_./@+-]+", text)
    codes = re.findall(r"\b(?:[A-Z][A-Z0-9_]{2,}|\d{3,})\b", text)
    explicit_ids = re.findall(r"\b(?:Frame|Goal)-[A-Za-z0-9_.:-]+\b", text)
    entities = list(dict.fromkeys(urls + paths + explicit_ids + codes))
    entities = entities[:32]

    inferred_scope = ""
    inferred_project = ""
    scope_entity = next(iter(urls or paths), "")
    if scope_entity:
        parsed = urlparse(scope_entity if "?" not in scope_entity else "")
        if parsed.scheme and parsed.netloc:
            inferred_scope = parsed.netloc
            inferred_project = parsed.netloc
        else:
            path_parts = scope_entity.rstrip("/").split("/")
            if scope_entity.startswith("./") and len(path_parts) > 1:
                inferred_scope = "./" + path_parts[1]
                inferred_project = path_parts[1]
            elif scope_entity.startswith("../") and len(path_parts) > 1:
                inferred_scope = "../" + path_parts[1]
                inferred_project = path_parts[1]
            elif scope_entity.startswith("/") and len([part for part in path_parts if part]) > 1:
                first_directory = next(part for part in path_parts if part)
                inferred_scope = "/" + first_directory
                inferred_project = first_directory
            elif scope_entity.startswith("~/") and len(path_parts) > 1:
                inferred_scope = "~/" + path_parts[1]
                inferred_project = path_parts[1]
            elif len(path_parts) > 1:
                inferred_scope = inferred_project = path_parts[0]
    scope = inferred_scope or channel or workspace or ""
    project_id = inferred_project or ""

    return {
        "intent": intent,
        "outcome": text,
        "scope": scope,
        "entities": entities,
        "projectID": project_id,
        "parentGoalID": "",
        "continuationOfGoalID": "",
        "dependencies": [],
    }


# -----------------------------------------------------------------------------
# Embedding providers
# -----------------------------------------------------------------------------

def _coerce_vector(value: Any) -> list[float]:
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return [float(x) for x in value]
    if hasattr(value, "tolist"):
        return [float(x) for x in value.tolist()]
    text = str(value).strip().replace("[", " ").replace("]", " ")
    text = text.replace("(", " ").replace(")", " ").replace(",", " ")
    nums = re.findall(r"[-+]?(?:\d*\.\d+|\d+\.?)(?:[eE][-+]?\d+)?", text)
    return [float(n) for n in nums]


def _embed_texts_openai(texts: list[str]) -> list[list[float]]:
    if not texts:
        return []
    client = _get_openai_client()
    response = client.embeddings.create(model=FRAME_EMBED_MODEL, input=texts)
    return [list(item.embedding) for item in response.data]


def _embed_texts_local(texts: list[str]) -> list[list[float]]:
    """
    Uses your existing local embedding module:
      lib_llm_ext.initLocalEmbedding()
      lib_llm_ext.useLocalEmbedding(text)
    """
    global _local_embedding_ready
    if not texts:
        return []

    if not _local_embedding_ready:
        try:
            lib_llm_ext.initLocalEmbedding()
        except Exception:
            pass
        _local_embedding_ready = True

    return [_coerce_vector(lib_llm_ext.useLocalEmbedding(str(t))) for t in texts]


def _embed_texts(texts: list[str], provider: str) -> list[list[float]]:
    provider = _provider_name(provider)
    if provider.lower() == "openai":
        return _embed_texts_openai(texts)
    if provider.lower() == "local":
        return _embed_texts_local(texts)
    raise ValueError(f"Unknown embedding provider: {provider}")


# -----------------------------------------------------------------------------
# Chroma upsert/search using explicit embeddings
# -----------------------------------------------------------------------------

def _existing_hashes(collection, ids: list[str]) -> dict[str, str]:
    if not ids:
        return {}
    try:
        result = collection.get(ids=ids, include=["metadatas"])
    except Exception:
        return {}
    out: dict[str, str] = {}
    for fid, meta in zip(result.get("ids", []) or [], result.get("metadatas", []) or []):
        if meta and "contentHash" in meta:
            out[str(fid)] = str(meta["contentHash"])
    return out


def _upsert_changed_frames(frames: list[dict[str, Any]], provider: str) -> dict[str, list[float]]:
    """
    Upserts only new/changed frames.
    Returns embeddings computed during this call: frameID -> embedding.
    """
    if not frames:
        return {}

    provider = _provider_name(provider)
    collection = _get_collection(provider)

    # Frames created outside a trusted channel context are not eligible for
    # cross-turn indexing; silently omit them instead of sharing an empty scope.
    frames = [f for f in frames if str(f.get("ownerID", "")).strip()]
    if not frames:
        return {}

    ids = [f["frameID"] for f in frames if f["frameID"] != "UNKNOWN"]
    old_hashes = _existing_hashes(collection, ids)

    changed_frames = []
    changed_docs = []
    changed_hashes = []

    for frame in frames:
        fid = frame["frameID"]
        if not fid or fid == "UNKNOWN":
            continue
        doc = _frame_document(frame)
        content_hash = _hash_text(
            f"{provider}:{FRAME_EMBED_MODEL}:{doc}:owner:{frame.get('ownerID', '')}"
        )
        if old_hashes.get(fid) == content_hash:
            continue
        changed_frames.append(frame)
        changed_docs.append(doc)
        changed_hashes.append(content_hash)

    if not changed_frames:
        return {}

    embeddings = _embed_texts(changed_docs, provider)
    computed: dict[str, list[float]] = {}

    upsert_ids = []
    upsert_docs = []
    upsert_metas = []
    upsert_embeddings = []

    for frame, doc, content_hash, emb in zip(changed_frames, changed_docs, changed_hashes, embeddings):
        fid = frame["frameID"]
        computed[fid] = emb
        upsert_ids.append(fid)
        upsert_docs.append(doc)
        upsert_metas.append(_frame_metadata(frame, provider, content_hash))
        upsert_embeddings.append(emb)

    collection.upsert(
        ids=upsert_ids,
        embeddings=upsert_embeddings,
        documents=upsert_docs,
        metadatas=upsert_metas,
    )

    return computed


def _search_top_k(query_frame: dict[str, Any], query_embedding: list[float], provider: str, top_k: int) -> list[dict[str, Any]]:
    owner_id = str(query_frame.get("ownerID", "")).strip()
    if not query_embedding or not owner_id:
        return []

    collection = _get_collection(provider)
    if collection.count() <= 1:
        return []

    result = collection.query(
        query_embeddings=[query_embedding],
        n_results=max(1, int(top_k) + 1),
        where={"ownerID": owner_id},
        include=["documents", "metadatas", "distances"],
    )

    ids = result.get("ids", [[]])[0]
    docs = result.get("documents", [[]])[0]
    metas = result.get("metadatas", [[]])[0]
    distances = result.get("distances", [[]])[0]

    hits: list[dict[str, Any]] = []
    for hit_id, doc, meta, distance in zip(ids, docs, metas, distances):
        if hit_id == query_frame["frameID"]:
            continue
        if str((meta or {}).get("ownerID", "")).strip() != owner_id:
            continue
        hits.append({
            "frameID": str(hit_id),
            "document": doc,
            "metadata": meta or {},
            "distance": float(distance),
        })
        if len(hits) >= int(top_k):
            break
    return hits


def _search_explicit_goal_targets(query_frame: dict[str, Any], provider: str) -> list[dict[str, Any]]:
    """Fetch explicitly referenced frames independently of embedding rank."""
    owner_id = str(query_frame.get("ownerID", "")).strip()
    if not owner_id:
        return []
    frame_ids = {
        _known_frame_id(query_frame.get("parentID")),
        _known_frame_id(query_frame.get("parentFrameID")),
        *_dependency_ids(query_frame.get("dependencies", "")),
    }
    goal_ids = {
        _known_frame_id(query_frame.get("parentGoalID")),
        _known_frame_id(query_frame.get("continuationOfGoalID")),
        *_dependency_ids(query_frame.get("dependencies", "")),
    }
    frame_ids.discard("")
    goal_ids.discard("")
    if not frame_ids and not goal_ids:
        return []
    collection = _get_collection(provider)
    own_id = _known_frame_id(query_frame.get("frameID"))
    hits_by_id: dict[str, dict[str, Any]] = {}

    def add_records(records: dict[str, Any]) -> None:
        for frame_id, document, metadata in zip(
            records.get("ids", []) or [],
            records.get("documents", []) or [],
            records.get("metadatas", []) or [],
        ):
            if frame_id == own_id:
                continue
            metadata = metadata or {}
            if str(metadata.get("ownerID", "")).strip() != owner_id:
                continue
            hits_by_id[str(frame_id)] = {
                "frameID": str(frame_id),
                "document": document or "",
                "metadata": metadata,
                "distance": 0.0,
            }

    if frame_ids:
        try:
            add_records(collection.get(ids=sorted(frame_ids), include=["documents", "metadatas"]))
        except Exception:
            pass
    for goal_id in sorted(goal_ids):
        try:
            add_records(collection.get(
                where={"goalID": goal_id}, include=["documents", "metadatas"]))
        except Exception:
            continue
    return list(hits_by_id.values())


# -----------------------------------------------------------------------------
# Symbolic frame relation rules
# -----------------------------------------------------------------------------

def _parse_relation_classes(relation_classes_repr: str) -> list[str]:
    classes = re.findall(r"[A-Za-z][A-Za-z0-9_\-]*", str(relation_classes_repr))
    ignored = {"RelationClasses", "ClassList", "List", "Set", "Class", "Classes"}
    classes = [c for c in classes if c not in ignored]
    return list(dict.fromkeys(classes)) if classes else ["RelatedButSeparate", "Unrelated"]


def _normalized_goal_text(value: Any) -> str:
    """Normalize goal text for exact, deterministic duplicate checks."""
    return " ".join(re.findall(r"[a-z0-9]+", _compact(value, 900).casefold()))


def _known_frame_id(value: Any) -> str:
    """Return an ID only when the frame actually has one recorded."""
    frame_id = _sym(value, default="")
    return "" if frame_id in {"", "UNKNOWN", "()"} else frame_id


def _candidate_frame_fields(hit: dict[str, Any]) -> dict[str, str]:
    """Read the structural fields needed by the symbolic rules."""
    document = str(hit.get("document") or "")
    metadata = hit.get("metadata") or {}
    return {
        "frameID": _known_frame_id(hit.get("frameID")),
        "parentID": _known_frame_id(metadata.get("parentID") or _first_field(
            document, ["parentID", "parent-frameID"], "")),
        "status": _sym(metadata.get("status"), default=""),
        "mode": _sym(metadata.get("mode"), default=""),
        "source": _sym(metadata.get("source"), default=""),
        "goal": _compact(_first_field(
            document, ["goal", "deliverable", "deliverables"], ""), 900),
        "deliverable": _compact(_first_field(
            document, ["deliverable", "deliverables"], ""), 900),
        "goalID": _known_frame_id(metadata.get("goalID") or _first_field(document, ["goalID", "goal-id"], "")),
        "intent": _sym(metadata.get("intent") or _first_field(document, ["intent"], ""), default=""),
        "outcome": _compact(metadata.get("outcome") or _first_field(document, ["outcome"], ""), 900),
        "scope": _compact(metadata.get("scope") or _first_field(document, ["scope"], ""), 900),
        "entities": metadata.get("entities") or _first_field(document, ["entities"], "()"),
        "projectID": _known_frame_id(metadata.get("projectID") or _first_field(document, ["projectID", "project-id"], "")),
        "parentGoalID": _known_frame_id(metadata.get("parentGoalID") or _first_field(document, ["parentGoalID", "parent-goalID"], "")),
        "continuationOfGoalID": _known_frame_id(
            metadata.get("continuationOfGoalID") or _first_field(document, ["continuationOfGoalID"], "")),
        "dependencies": metadata.get(
            "dependencies", _first_field(document, ["dependencies"], "()")),
    }


def cfv2_update_goal_spec(frame_id_repr: str, spec_repr: str, embedding_provider_repr: str = "Local") -> str:
    """Normalize local fields; relationship IDs remain composer-owned."""
    frame_id = _known_frame_id(frame_id_repr)
    if not frame_id:
        return "(GoalSpecUpdate InvalidFrameID ())"
    spec = _parse_goal_spec(_unquote_sexpr(spec_repr))
    if not spec["intent"] or spec["intent"].casefold() in {"unknown", "unspecified"}:
        return "(GoalSpecUpdate InvalidIntent ())"
    if not spec["outcome"]:
        return "(GoalSpecUpdate MissingOutcome ())"
    if len(spec["outcome"]) > 900 or len(spec["scope"]) > 400:
        return "(GoalSpecUpdate FieldTooLong ())"
    if spec["parentGoalID"] or spec["continuationOfGoalID"] or spec["dependencies"]:
        return "(GoalSpecUpdate RelationalFieldsAreComposerOwned ())"
    return _goal_spec_to_sexpr(spec)


def _goal_dependency_cycle(frame_id: str, proposed_dependencies: list[str], provider: str) -> bool | None:
    """Check whether new dependency edges would create a cycle in indexed goals."""
    try:
        collection = _get_collection(provider)
        records = collection.get(include=["metadatas"])
    except Exception:
        return None

    metadata_by_frame = {
        str(fid): meta or {}
        for fid, meta in zip(records.get("ids", []) or [], records.get("metadatas", []) or [])
    }
    own_metadata = metadata_by_frame.get(frame_id)
    if own_metadata is None:
        return None
    own_goal_id = _known_frame_id(own_metadata.get("goalID"))
    targets = {frame_id}
    if own_goal_id:
        targets.add(own_goal_id)

    edges: dict[str, set[str]] = {}
    for candidate_frame_id, metadata in metadata_by_frame.items():
        dependencies = _dependency_ids(metadata.get("dependencies", ""))
        goal_id = _known_frame_id(metadata.get("goalID"))
        edges[candidate_frame_id] = dependencies
        if goal_id:
            edges[goal_id] = dependencies

    visited: set[str] = set()
    pending = list(proposed_dependencies)
    while pending:
        dependency = pending.pop()
        if dependency in targets:
            return True
        if dependency in visited:
            continue
        visited.add(dependency)
        pending.extend(edges.get(dependency, ()))
    return False


def cfv2_validate_subgoal_spec(spec_repr: str) -> str:
    """Validate an explicit child-goal spec before MeTTa creates its frame."""
    spec = _parse_goal_spec(_unquote_sexpr(spec_repr))
    if not spec["parentGoalID"]:
        return "(GoalSpecUpdate MissingParentGoalID ())"
    if not spec["intent"] or spec["intent"].casefold() in {"unknown", "unspecified"}:
        return "(GoalSpecUpdate InvalidIntent ())"
    if not spec["outcome"]:
        return "(GoalSpecUpdate MissingOutcome ())"
    if not (spec["scope"] or spec["entities"] or spec["projectID"]):
        return "(GoalSpecUpdate MissingSubgoalAnchor ())"
    if len(spec["outcome"]) > 900 or len(spec["scope"]) > 400:
        return "(GoalSpecUpdate FieldTooLong ())"
    return _goal_spec_to_sexpr(spec)


def cfv2_validate_goal_spec(spec_repr: str) -> str:
    """Validate local structured fields for an autonomous goal frame."""
    spec = _parse_goal_spec(_unquote_sexpr(spec_repr))
    if not spec["intent"] or spec["intent"].casefold() in {"unknown", "unspecified"}:
        return "(GoalSpecUpdate InvalidIntent ())"
    if not spec["outcome"]:
        return "(GoalSpecUpdate MissingOutcome ())"
    if not (spec["scope"] or spec["entities"] or spec["projectID"]):
        return "(GoalSpecUpdate MissingGoalAnchor ())"
    if len(spec["outcome"]) > 900 or len(spec["scope"]) > 400:
        return "(GoalSpecUpdate FieldTooLong ())"
    return _goal_spec_to_sexpr(spec)


def _parse_goal_spec(spec_repr: str) -> dict[str, Any]:
    exprs = _find_exprs_with_head(str(spec_repr), "GoalSpec")
    expr = exprs[0] if exprs else str(spec_repr)
    entities_expr = _first_field(expr, ["entities"], "()")
    entities = re.findall(r'"((?:[^"\\]|\\.)*)"|([A-Za-z0-9_.:/@+-]+)', entities_expr)
    entity_values = [quoted or atom for quoted, atom in entities if (quoted or atom) not in {"entities"}]
    dependencies_expr = _first_field(expr, ["dependencies"], "()")
    return {
        "intent": _sym(_first_field(expr, ["intent"], ""), default=""),
        "outcome": _compact(_first_field(expr, ["outcome"], ""), 901),
        "scope": _compact(_first_field(expr, ["scope"], ""), 401),
        "entities": list(dict.fromkeys(entity_values))[:32],
        "projectID": _sym(_first_field(expr, ["projectID"], ""), default=""),
        "parentGoalID": _known_frame_id(_first_field(expr, ["parentGoalID"], "")),
        "continuationOfGoalID": _known_frame_id(_first_field(expr, ["continuationOfGoalID"], "")),
        "dependencies": sorted(_dependency_ids(dependencies_expr)),
    }


def _structured_goal_present(goal: dict[str, Any]) -> bool:
    """Whether a goal carries decision-ready fields beyond its free-text description."""
    return any((
        goal.get("intent") and str(goal["intent"]).lower() not in {"unknown", "unspecified"},
        goal.get("scope"),
        goal.get("entities") not in (None, "", "()", "[]"),
        goal.get("projectID"),
        goal.get("parentGoalID"),
        goal.get("continuationOfGoalID"),
        _dependency_ids(goal.get("dependencies", "")),
    ))


def _structured_spec_matches(left: dict[str, Any], right: dict[str, Any]) -> bool:
    """Compare semantic goal fields, not phrasing, when both specs are complete."""
    if not _structured_spec_complete(left) or not _structured_spec_complete(right):
        return False
    if str(left.get("intent", "")).casefold() != str(right.get("intent", "")).casefold():
        return False
    if _normalized_goal_text(left.get("outcome")) != _normalized_goal_text(right.get("outcome")):
        return False
    if _normalized_goal_text(left.get("scope")) != _normalized_goal_text(right.get("scope")):
        return False
    left_entities, right_entities = _entity_keys(left.get("entities")), _entity_keys(right.get("entities"))
    if left_entities and right_entities and left_entities != right_entities:
        return False
    left_project, right_project = left.get("projectID", ""), right.get("projectID", "")
    if left_project and right_project and left_project != right_project:
        return False
    left_scope, right_scope = _normalized_goal_text(left.get("scope")), _normalized_goal_text(right.get("scope"))
    if left_scope and right_scope and left_scope != right_scope:
        return False
    return True


def _entity_keys(value: Any) -> set[str]:
    if isinstance(value, (list, tuple, set)):
        values = value
    else:
        values = re.findall(r"[A-Za-z0-9_.:-]+", str(value or ""))
    return {str(item).casefold() for item in values if str(item).casefold() not in {"entities"}}


def _symbolic_relation(query: dict[str, Any], candidate: dict[str, Any]) -> tuple[str, str] | None:
    """Apply frame algebra conservatively, from explicit links to full specs.

    Evidence and effects:
    * DuplicateOf: matching intent/outcome and compatible explicit anchors,
      with an active candidate of the same source and mode; MeTTa reuses it.
    * SubgoalOf / ParentOf: explicit parent-goal/frame IDs; that action creates
      a child and records the edge. Text overlap alone never creates a subgoal.
    * DependsOn / Blocks: explicit frame IDs in structured dependency fields;
      both remain separate frames and retain a graph edge.
    * ContinuationOf: explicit continuation goal ID, or a fully specified,
      anchored matching goal; MeTTa reuses only active candidates.
    * RelatedButSeparate: explicit shared project/parent, or identical wording
      without enough structured evidence; MeTTa creates a separate frame and
      keeps the relation edge.
    * No sufficient structured evidence: no relation is emitted; MeTTa creates
      a separate frame. Embedding matches alone never authorize a mutation.
    """
    query_goal = _normalized_goal_text(query.get("goal") or query.get("deliverable", ""))
    candidate_goal = _normalized_goal_text(candidate.get("goal") or candidate.get("deliverable", ""))
    query_mode = str(query.get("mode", "")).lower()
    candidate_mode = str(candidate.get("mode", "")).lower()
    same_mode = (
        query_mode == candidate_mode
        if query_mode or candidate_mode
        else True
    )
    same_source = (
        str(query.get("source", "")).lower() == str(candidate.get("source", "")).lower()
    )
    active_candidate = str(candidate.get("status", "")).lower() in {
        "active", "focused", "suspended", "blocked"
    }

    query_id = _known_frame_id(query.get("frameID"))
    candidate_id = _known_frame_id(candidate.get("frameID"))
    query_parent = _known_frame_id(query.get("parentID"))
    candidate_parent = _known_frame_id(candidate.get("parentID"))
    query_dependencies = _dependency_ids(query.get("dependencies", ""))
    candidate_dependencies = _dependency_ids(candidate.get("dependencies", ""))
    query_goal_id = _known_frame_id(query.get("goalID"))
    candidate_goal_id = _known_frame_id(candidate.get("goalID"))

    # Explicit dependency edges are stronger evidence than lexical similarity.
    # They are represented as frame IDs in the Goal/Frame dependency field.
    if candidate_id and candidate_id in query_dependencies:
        return "DependsOn", "The query goal explicitly depends on this frame."
    if candidate_goal_id and candidate_goal_id in query_dependencies:
        return "DependsOn", "The query goal explicitly depends on this goal."
    if query_id and query_id in candidate_dependencies:
        return "Blocks", "The candidate goal explicitly depends on the query frame."
    if query_goal_id and query_goal_id in candidate_dependencies:
        return "Blocks", "The candidate goal explicitly depends on the query goal."

    if _known_frame_id(query.get("parentGoalID")) == candidate_goal_id and candidate_goal_id:
        if not _subgoal_spec_is_admissible(query, candidate):
            return "RelatedButSeparate", "The parent is explicit, but the child goal lacks compatible scope/anchor evidence."
        if not active_candidate:
            return "RelatedButSeparate", "The explicitly named parent is not active for new subgoals."
        return "SubgoalOf", "The query explicitly names this active goal as its parent."
    if _known_frame_id(query.get("parentGoalID")) == candidate_id and candidate_id:
        if not _subgoal_spec_is_admissible(query, candidate):
            return "RelatedButSeparate", "The parent frame is explicit, but child evidence is incomplete or incompatible."
        if not active_candidate:
            return "RelatedButSeparate", "The explicitly named parent frame is not active for new subgoals."
        return "SubgoalOf", "The query explicitly names this active frame as its parent."
    if _known_frame_id(query.get("continuationOfGoalID")) == candidate_goal_id and candidate_goal_id:
        if str(candidate.get("status", "")).casefold() == "completed":
            return "FollowUp", "The explicitly continued goal is completed; preserve it and create a linked follow-up."
        if active_candidate and same_mode and same_source and _structured_spec_complete(query):
            return "ContinuationOf", "The query explicitly continues this active goal ID."
        return "RelatedButSeparate", "The continuation target is not eligible for in-place reuse."
    if query_goal_id and query_goal_id == candidate_goal_id:
        if candidate.get("status", "").lower() == "completed":
            return "FollowUp", "The matching goal is completed; preserve it and create a linked follow-up."
        if _structured_spec_matches(query, candidate) and active_candidate and same_mode and same_source:
            return "DuplicateOf", "The stable goal ID and structured goal specification match."
        if active_candidate and same_mode and same_source and _structured_spec_complete(query):
            return "ContinuationOf", "The incoming request references the same stable goal ID."

    if query_parent and query_parent == candidate_id:
        return "SubgoalOf", "The query frame names this candidate as its parent."
    if candidate_parent and candidate_parent == query_id:
        return "ParentOf", "The candidate frame names the query frame as its parent."
    if query_parent and query_parent == candidate_parent:
        return "RelatedButSeparate", "The frames share an explicit parent but remain separate."

    query_has_structure = _structured_goal_present(query)
    candidate_has_structure = _structured_goal_present(candidate)
    if query_goal and query_goal == candidate_goal:
        if candidate.get("status", "").lower() == "completed":
            return "FollowUp", "The matching goal is completed; preserve it and create a linked follow-up."
        if _structured_spec_matches(query, candidate) and active_candidate and same_mode and same_source:
            return "DuplicateOf", "The complete anchored goal specifications match."
        return "RelatedButSeparate", "The text matches, but complete anchored goal evidence does not support reuse."

    if query_has_structure and candidate_has_structure:
        if _structured_spec_matches(query, candidate) and active_candidate and same_mode and same_source:
            return "DuplicateOf", "Intent, outcome, scope, and entities match in the structured goal specs."
        query_project = _known_frame_id(query.get("projectID"))
        candidate_project = _known_frame_id(candidate.get("projectID"))
        if query_project and query_project == candidate_project:
            return "RelatedButSeparate", "The goals share an explicit project ID but have different specifications."
        # Complete structured goals with no matching relationship evidence do
        # not fall back to lexical overlap.
        # Similarity is retrieval only. Without a declared relation or a full
        # anchored match, leave the candidate undecided and create a new frame.
    return None


def _structured_spec_complete(goal: dict[str, Any]) -> bool:
    intent_and_outcome = bool(
        goal.get("intent")
        and str(goal["intent"]).casefold() not in {"unknown", "unspecified"}
        and str(goal.get("outcome", "")).strip()
    )
    has_anchor = bool(
        _entity_keys(goal.get("entities"))
        or str(goal.get("scope", "")).strip()
        or goal.get("projectID")
        or goal.get("continuationOfGoalID")
    )
    return intent_and_outcome and has_anchor


def _subgoal_spec_is_admissible(query: dict[str, Any], candidate: dict[str, Any]) -> bool:
    """Require an anchored child goal with scope compatible with its parent."""
    if not query.get("intent") or str(query["intent"]).casefold() in {"unknown", "unspecified"}:
        return False
    if not str(query.get("outcome", "")).strip():
        return False
    query_anchors = _entity_keys(query.get("entities")) | _entity_keys(query.get("projectID"))
    query_scope = _normalized_goal_text(query.get("scope"))
    if not query_anchors and not query_scope:
        return False
    candidate_anchors = _entity_keys(candidate.get("entities")) | _entity_keys(candidate.get("projectID"))
    candidate_scope = _normalized_goal_text(candidate.get("scope"))
    if not candidate_anchors and not candidate_scope:
        return False
    nested_scope = bool(query_scope and candidate_scope and (
        query_scope == candidate_scope
        or query_scope in candidate_scope
        or candidate_scope in query_scope
    ))
    query_project = _normalized_goal_text(query.get("projectID"))
    candidate_project = _normalized_goal_text(candidate.get("projectID"))
    same_project = bool(query_project and candidate_project and query_project == candidate_project)
    entity_overlap = bool(query_anchors & (_entity_keys(candidate.get("entities")) | _entity_keys(candidate.get("projectID"))))
    if query_project and candidate_project and query_project != candidate_project and not entity_overlap:
        return False
    if query_scope and candidate_scope and not (nested_scope or same_project or entity_overlap):
        return False
    if query_anchors and candidate_anchors and not (entity_overlap or same_project or nested_scope):
        return False
    return True


def _dependency_ids(value: Any) -> set[str]:
    """Extract frame IDs from structured dependency atoms/collections."""
    text = str(value or "")
    identifiers = re.findall(r"(?:frameID|FrameID|dependsOn|DependsOn)\s+([A-Za-z0-9_.:-]+)", text)
    # Also accept a plain list of frame IDs, while excluding common empty/list
    # markers. This keeps the parser compatible with the project's S-expr data.
    if not identifiers:
        identifiers = re.findall(r"[A-Za-z][A-Za-z0-9_.:-]*", text)
    return {item for item in identifiers if item not in {"FrameDependency", "Dependencies"}}


def _classify_relations(query_frame: dict[str, Any], hits: list[dict[str, Any]], relation_classes: list[str]) -> list[dict[str, Any]]:
    """Classify retrieved candidates using explicit frame-algebra rules.

    Similarity search supplies candidates only. Rules use explicit links,
    compatible structured goal fields, and exact normalized outcome matches.
    Candidates without those signals are left unclassified.
    """
    if not hits:
        return []

    allowed = set(relation_classes)
    relations: list[dict[str, Any]] = []
    for hit in hits:
        candidate = _candidate_frame_fields(hit)
        if not candidate["frameID"]:
            continue

        decision = _symbolic_relation(query_frame, candidate)
        if decision is None:
            continue
        relation_class, reason = decision
        if relation_class not in allowed:
            continue

        relations.append({
            "frameID1": query_frame["frameID"],
            "frameID2": candidate["frameID"],
            "class": relation_class,
            "reason": reason,
            "confidence": 1.0,
        })
    return relations


def _relations_to_sexpr(relations: list[dict[str, Any]]) -> str:
    if not relations:
        return "()"
    atoms = []
    for relation in relations:
        atoms.append(
            f"(Relation "
            f"(FrameID-1 {relation['frameID1']}) "
            f"(FrameID-2 {relation['frameID2']}) "
            f"(Class {relation['class']}) "
            f"(Reason {_quote(relation['reason'])}) "
            f"(Confidence {relation['confidence']:.4f}))"
        )
    return f"({' '.join(atoms)})"


# -----------------------------------------------------------------------------
# Main MeTTa py-call entrypoint
# -----------------------------------------------------------------------------

def cfv2_compose_frame_relations(
    compact_frames_repr: str,
    query_frame_id_repr: str,
    relation_classes_repr: str,
    embedding_provider_repr: str = "OpenAI",
    top_k: int = 20,
) -> str:
    """
    Args:
        compact_frames_repr:
            repr string containing compact Frame atoms, with no embedding field.

        query_frame_id_repr:
            current/new frame ID.

        relation_classes_repr:
            allowed classes, e.g.
            (DuplicateOf ContinuationOf SubgoalOf ParentOf DependsOn Blocks
             Supersedes SameProject SameFailureCluster RelatedButSeparate Unrelated)

        embedding_provider_repr:
            OpenAI or Local. Local calls lib_llm_ext.useLocalEmbedding.

        top_k:
            retrieved candidate count (20 by default to reduce shortlist misses).

    Returns:
        String S-expression:
        ((Relation (FrameID-1 FrameA) (FrameID-2 FrameB)
                   (Class DuplicateOf) (Reason "...") (Confidence 1.0000)) ...)

        Embeddings retrieve candidates; explicit symbolic rules classify them.
    """
    provider = _provider_name(embedding_provider_repr)
    frames = _parse_frame_sketches(compact_frames_repr)
    query_frame_id = _sym(query_frame_id_repr)
    relation_classes = _parse_relation_classes(relation_classes_repr)

    if not frames or not query_frame_id:
        return "()"

    frame_by_id = {frame["frameID"]: frame for frame in frames}
    query_frame = frame_by_id.get(query_frame_id)
    if query_frame is None:
        return "()"

    explicit_hits = _search_explicit_goal_targets(query_frame, provider)
    if explicit_hits:
        # Explicit graph IDs are authoritative and do not need embedding rank.
        hits = explicit_hits
    else:
        # Composition must not index a speculative frame before the caller
        # decides whether to reuse an existing frame or create a new one.
        query_embedding = _embed_texts([_frame_document(query_frame)], provider)[0]
        hits = _search_top_k(query_frame, query_embedding, provider, top_k)
    if not hits:
        return "()"

    relations = _classify_relations(query_frame, hits, relation_classes)
    return _relations_to_sexpr(relations)


def cfv2_index_frame(compact_frame_repr: str, embedding_provider_repr: str = "OpenAI") -> str:
    """Index a frame after MeTTa has committed it to an active/completed space."""
    frames = _parse_frame_sketches(compact_frame_repr)
    if not frames:
        return "()"
    _upsert_changed_frames(frames, _provider_name(embedding_provider_repr))
    return "FRAME-INDEXED"
