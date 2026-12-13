"""Letter B — copy or move one file.

SAFETY: a move/copy never silently overwrites. If the destination exists with different content,
the order must carry overwrite=true (only possible inside an owner-approved plan) and the old
destination is staged into quarantine first.
"""
from __future__ import annotations

import os
import shutil
import uuid
from pathlib import Path

from .common import Refuse, check_path, file_rec, load_intent, qdir, run, save_intent, stage, unstage
from ..util import sha256_file

LETTER = "B"


def _is_same_file(src: Path, dst: Path) -> bool:
    try:
        return dst.exists() and src.exists() and os.path.samefile(src, dst)
    except OSError:
        return False


def _is_same_parent(src: Path, dst: Path) -> bool:
    if src.parent == dst.parent:
        return True
    try:
        return src.parent.exists() and dst.parent.exists() and os.path.samefile(src.parent, dst.parent)
    except OSError:
        return False


def _is_case_only_rename(src: Path, dst: Path) -> bool:
    return _is_same_parent(src, dst) and src.name.lower() == dst.name.lower() and src.name != dst.name


def _unique_sibling_tmp(path: Path) -> Path:
    for _ in range(32):
        cand = path.with_name(f".{path.name}.pcmcp-rename-{uuid.uuid4().hex[:12]}")
        if not cand.exists() and not cand.is_symlink():
            return cand
    raise RuntimeError(f"could not allocate unique temp name next to {path}")


def _rename_case_only(src: Path, dst: Path) -> None:
    tmp = _unique_sibling_tmp(src)
    os.replace(src, tmp)
    try:
        os.replace(tmp, dst)
    except Exception:
        try:
            if tmp.exists() and not src.exists():
                os.replace(tmp, src)
        except OSError:
            pass
        raise


def _copy_atomic(src, dst):
    tmp = dst.with_name(dst.name + ".pcmcp-tmp")
    dst.parent.mkdir(parents=True, exist_ok=True)
    try:
        shutil.copy2(str(src), str(tmp))
        os.replace(tmp, dst)
    except Exception:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _transfer(order, mode, move: bool):
    params = order["params"]
    src, dst = check_path(order, params["src"]), check_path(order, params["dst"])
    expect = params.get("expect_sha256")
    intent = load_intent(order)

    # Resume path: a previous run already finished this op before the crash.
    if intent is not None:
        if intent.get("same_file") and sha256_file(dst) == intent["src_sha256"]:
            return _done(order, src, dst, intent, move, status="already_done")
        if move and intent.get("case_only_rename"):
            entries = set(os.listdir(dst.parent)) if dst.parent.is_dir() else set()
            if dst.name in entries and sha256_file(dst) == intent["src_sha256"]:
                return _done(order, src, dst, intent, move, status="already_done")
        elif move and not src.exists() and sha256_file(dst) == intent["src_sha256"]:
            return _done(order, src, dst, intent, move, status="already_done")
        elif not move and sha256_file(dst) == intent["src_sha256"]:
            return _done(order, src, dst, intent, move, status="already_done")

    src_sha = sha256_file(src)
    if src_sha is None:
        raise Refuse(f"source missing: {src}")
    if expect and src_sha != expect:
        raise Refuse(f"source changed since the plan was approved: {src}")
    dst_sha = sha256_file(dst)
    if dst.exists() and dst.is_dir():
        raise Refuse(f"destination is a folder: {dst}")

    same_file = _is_same_file(src, dst)
    same_entry = same_file and (str(src) == str(dst) or (_is_same_parent(src, dst) and src.name == dst.name))
    case_only = _is_case_only_rename(src, dst)

    if same_entry or (not move and same_file and case_only):
        if mode == "dry_run":
            return {"status": "already_done", "src": str(src), "dst": str(dst),
                    "files": [file_rec("src", src, src_sha, src_sha), file_rec("dst", dst, src_sha, src_sha)]}
        if intent is None:
            intent = {"src_sha256": src_sha, "dst_sha256_before": dst_sha, "same_file": True}
            save_intent(order, intent)
        return _done(order, src, dst, intent, move, status="already_done")

    if move and case_only and (same_file or not dst.exists()):
        if mode == "dry_run":
            return {"status": "would_do", "src": str(src), "dst": str(dst),
                    "files": [file_rec("src", src, src_sha, None), file_rec("dst", dst, dst_sha, src_sha)]}
        if intent is None:
            intent = {"src_sha256": src_sha, "dst_sha256_before": dst_sha, "case_only_rename": True}
            save_intent(order, intent)
        _rename_case_only(src, dst)
        if sha256_file(dst) != src_sha:
            raise RuntimeError(f"post-transfer hash mismatch at {dst}")
        return _done(order, src, dst, intent, move)

    if dst_sha is not None and dst_sha != src_sha and not params.get("overwrite"):
        raise Refuse(f"destination exists and overwrite was not approved: {dst}")

    if mode == "dry_run":
        return {"status": "would_do", "src": str(src), "dst": str(dst),
                "files": [file_rec("src", src, src_sha, None if move else src_sha), file_rec("dst", dst, dst_sha, src_sha)]}

    if intent is None:
        intent = {"src_sha256": src_sha, "dst_sha256_before": dst_sha}
        save_intent(order, intent)
    if dst_sha is not None and dst_sha != src_sha:
        stage(dst, qdir(order, "overwritten", dst.name))
    if move:
        if dst.exists():  # identical content already at destination: stage the redundant source, never delete
            stage(src, qdir(order, "identical_src", src.name))
        else:
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(src), str(dst))
    else:
        if sha256_file(dst) != src_sha:
            _copy_atomic(src, dst)
    if sha256_file(dst) != src_sha:
        raise RuntimeError(f"post-transfer hash mismatch at {dst}")
    return _done(order, src, dst, intent, move)


def _done(order, src, dst, intent, move, status="done"):
    same_file = bool(intent.get("same_file"))
    case_only = bool(intent.get("case_only_rename"))
    overwritten = not same_file and not case_only and intent["dst_sha256_before"] not in (None, intent["src_sha256"])
    identical_staged = move and not same_file and not case_only and intent["dst_sha256_before"] == intent["src_sha256"]
    src_after = intent["src_sha256"] if (not move or same_file) else None
    return {"status": status, "src": str(src), "dst": str(dst),
            "files": [file_rec("src", src, intent["src_sha256"], src_after),
                      file_rec("dst", dst, intent["dst_sha256_before"], intent["src_sha256"])],
            "undo": {"kind": "move_back" if move else "unstage_copy", "src": str(src), "dst": str(dst),
                     "sha256": intent["src_sha256"], "overwritten": overwritten,
                     "overwritten_sha256": intent["dst_sha256_before"] if overwritten else None,
                     "identical_src_staged": identical_staged,
                     "same_file": same_file,
                     "case_only_rename": case_only}}


def copy(order, mode):
    return _transfer(order, mode, move=False)


def move(order, mode):
    return _transfer(order, mode, move=True)


def _restore_overwritten(order, u, dst):
    if u.get("overwritten"):
        unstage(qdir(order, "overwritten", dst.name), dst, u["overwritten_sha256"])


def undo_move(order, mode):
    u = order["undo"]
    src, dst = check_path(order, u["src"]), check_path(order, u["dst"])
    if mode == "dry_run":
        return {"status": "already_done" if u.get("same_file") else "would_do", "src": str(dst), "dst": str(src)}
    if u.get("same_file"):
        if sha256_file(src) != u["sha256"]:
            raise Refuse(f"file changed since the move: {src}")
        return {"status": "already_done", "src": str(dst), "dst": str(src),
                "files": [file_rec("restored", src, u["sha256"], u["sha256"])]}
    if u.get("case_only_rename"):
        entries = set(os.listdir(src.parent)) if src.parent.is_dir() else set()
        if src.name in entries and dst.name not in entries and sha256_file(src) == u["sha256"]:
            return {"status": "already_done", "src": str(dst), "dst": str(src),
                    "files": [file_rec("restored", src, u["sha256"], u["sha256"])]}
        if src.exists() and not _is_same_file(src, dst):
            raise Refuse(f"original location is occupied, will not overwrite: {src}")
        if sha256_file(dst) != u["sha256"]:
            raise Refuse(f"moved file changed since the move: {dst}")
        _rename_case_only(dst, src)
        return {"status": "done", "src": str(dst), "dst": str(src),
                "files": [file_rec("restored", src, None, sha256_file(src))]}
    if u.get("identical_src_staged"):
        unstage(qdir(order, "identical_src", src.name), src, u["sha256"])
    elif not (src.exists() and sha256_file(src) == u["sha256"] and not dst.exists()):
        if src.exists():
            raise Refuse(f"original location is occupied, will not overwrite: {src}")
        if sha256_file(dst) != u["sha256"]:
            raise Refuse(f"moved file changed since the move: {dst}")
        src.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(dst), str(src))
    _restore_overwritten(order, u, dst)
    return {"status": "done", "src": str(dst), "dst": str(src),
            "files": [file_rec("restored", src, None, sha256_file(src))]}


def undo_copy(order, mode):
    u = order["undo"]
    dst = check_path(order, u["dst"])
    if mode == "dry_run":
        return {"status": "already_done" if u.get("same_file") else "would_do", "dst": str(dst)}
    if u.get("same_file"):
        if sha256_file(dst) != u["sha256"]:
            raise Refuse(f"copy changed since it was made: {dst}")
        return {"status": "already_done", "files": [file_rec("same_file", dst, u["sha256"], u["sha256"])]}
    if dst.exists():
        if sha256_file(dst) != u["sha256"]:
            raise Refuse(f"copy changed since it was made: {dst}")
        stage(dst, qdir(order, "undo", dst.name))
    _restore_overwritten(order, u, dst)
    return {"status": "done", "files": [file_rec("copy_staged", dst, u["sha256"], None)]}


HANDLERS = {"copy": copy, "move": move}
UNDO_HANDLERS = {"copy": undo_copy, "move": undo_move}


if __name__ == "__main__":
    run(LETTER, HANDLERS, UNDO_HANDLERS)
