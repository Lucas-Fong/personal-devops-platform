"""Read-only historical code lookup across project Git history and workbench tasks.

The workbench never switches branches, edits refs or reads uncommitted files here.
Every lookup is scoped to the repository bound to one project.
"""
import difflib
import fnmatch
from pathlib import Path
import re

import pipeline as p

MAX_QUERY = 240
MAX_PATH = 400
MAX_COMMITS = 180
MAX_RESULTS = 40
MAX_FILES = 80
MAX_FILE_BYTES = 300_000
MAX_DIFF_LINES = 600
MAX_DIFF_CHARS = 40_000

HEX = re.compile(r"^[0-9a-fA-F]{7,40}$")
SHA = re.compile(r"^[0-9a-f]{40}$")
REF = re.compile(r"^[A-Za-z0-9._/@+-]+$")
SENSITIVE_NAMES = {
    ".env", ".netrc", ".npmrc", ".pypirc", "credentials", "credentials.json",
    "secrets", "secrets.json", "id_rsa", "id_ed25519", "id_ecdsa", "authorized_keys",
}
SENSITIVE_SUFFIXES = (".pem", ".key", ".p12", ".pfx", ".keystore", ".jks", ".mobileprovision")
SENSITIVE_DIRS = {".ssh", ".aws", ".gnupg", ".kube"}


def _sensitive(path):
    parts = [part.casefold() for part in path.split("/") if part]
    if not parts:
        return False
    name = parts[-1]
    if name in SENSITIVE_NAMES or name.startswith(".env.") or any(name.endswith(s) for s in SENSITIVE_SUFFIXES):
        return True
    return any(part in SENSITIVE_DIRS for part in parts[:-1])


def _clean(text, limit=180):
    line = p.clean(str(text or "")).splitlines()[0] if str(text or "").strip() else "Git 读取失败"
    return line[:limit]


def _git(root, *args, timeout=12):
    try:
        return p.git(root, *args, timeout=timeout)
    except (p.Invalid, OSError) as exc:
        raise p.Invalid("无法读取 Git 历史：" + _clean(exc)) from exc


def _is_repo(root):
    try:
        return Path(p.git(root, "rev-parse", "--show-toplevel", timeout=8)).resolve() == root.resolve()
    except (p.Invalid, OSError, ValueError):
        return False


def _project_repo(board, project_id, strict=False):
    project = board.projects.get(project_id)
    if not project:
        raise p.Invalid("项目不存在")
    repo = project.get("repo")
    if not repo:
        if strict:
            raise p.Invalid("该项目未绑定 Git 仓库")
        return None, project
    root = Path(repo).expanduser()
    if root.is_symlink() or not root.is_dir() or not _is_repo(root):
        if strict:
            raise p.Invalid("项目绑定的 Git 仓库不可读或已移动")
        return None, project
    return root.resolve(), project


def _safe_path(raw):
    if not isinstance(raw, str):
        raise p.Invalid("文件路径无效")
    text = raw.strip()
    if not text:
        return ""
    if len(text) > MAX_PATH or "\x00" in text:
        raise p.Invalid("文件路径无效")
    text = text.replace("\\", "/")
    if text.startswith("/") or re.match(r"^[A-Za-z]:", text):
        raise p.Invalid("请填写仓库内的相对路径")
    parts = [part for part in text.split("/") if part not in ("", ".")]
    if not parts or any(part == ".." for part in parts):
        raise p.Invalid("文件路径不能包含上级目录")
    return "/".join(parts)


def _safe_ref(raw):
    if not isinstance(raw, str):
        return ""
    text = raw.strip()
    if len(text) > 120 or "\x00" in text or ".." in text or text.startswith("-"):
        raise p.Invalid("分支或标签名称无效")
    if text and not REF.fullmatch(text):
        raise p.Invalid("分支或标签名称无效")
    return text


def _resolve(root, value):
    if not isinstance(value, str) or not value.strip():
        raise p.Invalid("缺少历史版本")
    text = value.strip()
    if not (HEX.fullmatch(text) or (REF.fullmatch(text) and not text.startswith("-") and ".." not in text)):
        raise p.Invalid("历史版本格式无效")
    try:
        sha = p.git(root, "rev-parse", "--verify", text + "^{commit}", timeout=10)
    except (p.Invalid, OSError) as exc:
        raise p.Invalid("找不到该历史提交或分支") from exc
    if not SHA.fullmatch(sha):
        raise p.Invalid("找不到该历史提交或分支")
    return sha


def _head(root):
    try:
        sha = p.git(root, "rev-parse", "--verify", "HEAD^{commit}", timeout=8)
    except (p.Invalid, OSError):
        return ""
    return sha if SHA.fullmatch(sha) else ""


def _refs(root):
    try:
        out = p.git(root, "for-each-ref", "--format=%(refname)%09%(refname:short)%09%(objectname)%09%(objecttype)%09%(*objectname)%09%(*objecttype)%09%(subject)",
                    "refs/heads", "refs/tags", timeout=10)
    except (p.Invalid, OSError):
        return []
    refs = []
    for line in out.splitlines():
        parts = line.split("\t")
        if len(parts) < 7:
            continue
        full, name, obj, typ, peeled, peeled_typ, subject = parts[:7]
        commit = peeled if typ == "tag" and peeled_typ == "commit" and peeled else obj if typ == "commit" else ""
        if commit and SHA.fullmatch(commit):
            refs.append({"full": full, "name": name, "commit": commit,
                         "type": "tag" if typ == "tag" else "branch", "subject": subject[:160]})
    return refs


def _reachable(root, refs, limit=MAX_COMMITS):
    """Commits reachable from the given local branches/tags, bounded by the log limit."""
    found = set()
    for ref in refs[:40]:
        try:
            out = p.git(root, "rev-list", "--max-count=" + str(limit), ref["full"], timeout=15)
        except (p.Invalid, OSError):
            continue
        found.update(line.strip() for line in out.splitlines() if SHA.fullmatch(line.strip()))
    return found


def _containing_refs(root, sha, limit=8):
    """Branches and tags whose history contains this commit, for read-only display."""
    try:
        out = p.git(root, "for-each-ref", "--contains", sha,
                    "--format=%(refname:short)%09%(objecttype)", "refs/heads", "refs/tags", timeout=10)
    except (p.Invalid, OSError):
        return []
    rows = []
    for line in out.splitlines():
        parts = line.split("\t")
        if len(parts) < 2 or not parts[0] or any(row["name"] == parts[0] for row in rows):
            continue
        rows.append({"name": parts[0], "type": "tag" if parts[1] == "tag" else "branch"})
        if len(rows) >= limit:
            break
    return rows


def _log_commits(root, refs, head, limit=MAX_COMMITS):
    if not refs and not head:
        return []
    fmt = "%x1e%H%x1f%h%x1f%an%x1f%aI%x1f%s%x1f%b%x1f"
    args = ["log", "--max-count=" + str(limit), "--date-order", "--no-renames", "--root",
            "--name-only", "--format=" + fmt]
    if refs:
        args.extend(["--branches", "--tags"])
    if head:
        args.append("HEAD")
    try:
        out = p.git(root, *args, timeout=20, strip=False)
    except (p.Invalid, OSError) as exc:
        text = str(exc).lower()
        if any(word in text for word in ("does not have any commits", "bad default revision",
                                         "unknown revision", "ambiguous argument 'head'", "needed a single revision")):
            return []
        raise p.Invalid("无法读取 Git 历史：" + _clean(exc)) from exc
    refmap = {}
    for item in refs:
        refmap.setdefault(item["commit"], []).append({"name": item["name"], "type": item["type"]})
    if head and head not in refmap:
        refmap[head] = [{"name": "HEAD", "type": "head"}]
    commits = []
    for chunk in out.split("\x1e"):
        chunk = chunk.lstrip("\n")
        if not chunk:
            continue
        parts = chunk.split("\x1f", 6)
        if len(parts) < 7:
            continue
        sha, short, author, date, subject, body, rest = parts
        if not SHA.fullmatch(sha):
            continue
        files, seen = [], set()
        for line in rest.splitlines():
            name = line.strip()
            if name and name not in seen:
                seen.add(name)
                files.append(name)
        commits.append({"source": "project", "sha": sha, "short": short, "author": author[:80],
                        "date": date[:32], "subject": subject[:200], "body": body[:1200],
                        "refs": refmap.get(sha, []), "files": files[:MAX_FILES + 1],
                        "filesTruncated": len(files) > MAX_FILES})
    return commits


def _content_commits(root, refs, head, terms, limit=MAX_COMMITS):
    if (not refs and not head) or not terms:
        return []
    args = ["log", "--max-count=" + str(limit), "--format=%H", "--root"]
    if refs:
        args.extend(["--branches", "--tags"])
    if head:
        args.append("HEAD")
    hits = []
    for term in terms[:3]:
        if len(term) < 2:
            continue
        try:
            out = p.git(root, *args, "-S" + term, "--", timeout=20)
        except (p.Invalid, OSError):
            continue
        for line in out.splitlines():
            sha = line.strip()
            if SHA.fullmatch(sha) and sha not in hits:
                hits.append(sha)
    return hits


def _commit_info(root, sha):
    sha = _resolve(root, sha)
    try:
        out = p.git(root, "show", "-s", "--format=%H%x1f%h%x1f%an%x1f%aI%x1f%s%x1f%b", sha, timeout=10, strip=False)
    except (p.Invalid, OSError) as exc:
        raise p.Invalid("无法读取该历史提交：" + _clean(exc)) from exc
    parts = out.split("\x1f", 5)
    if len(parts) < 6 or not SHA.fullmatch(parts[0]):
        raise p.Invalid("无法读取该历史提交")
    return {"source": "project", "sha": parts[0], "short": parts[1], "author": parts[2][:80],
            "date": parts[3][:32], "subject": parts[4][:200], "body": parts[5][:1200]}


def _parent(root, sha):
    try:
        value = p.git(root, "rev-parse", "--verify", sha + "^", timeout=8)
    except (p.Invalid, OSError):
        return ""
    return value if SHA.fullmatch(value) else ""


def _files_for(root, sha, base=""):
    try:
        if base and base != sha:
            out = p.git(root, "--literal-pathspecs", "diff", "--name-only", "--no-renames", "-z", base, sha, timeout=12)
        else:
            out = p.git(root, "diff-tree", "--root", "--no-commit-id", "--name-only", "-r", "--no-renames", "-z", sha, timeout=12)
    except (p.Invalid, OSError):
        return []
    return [item for item in out.split("\0") if item]


def _ls_tree(root, sha, path):
    try:
        out = p.git(root, "--literal-pathspecs", "ls-tree", "-z", sha, "--", path, timeout=10)
    except (p.Invalid, OSError) as exc:
        raise p.Invalid("无法读取历史文件：" + _clean(exc)) from exc
    for entry in out.split("\0"):
        if not entry:
            continue
        meta, _, name = entry.partition("\t")
        if name != path:
            continue
        fields = meta.split()
        if len(fields) == 3:
            return fields[0], fields[1], fields[2]
    return None


def _looks_binary(text):
    sample = text[:4096]
    if not sample:
        return False
    bad = sum(1 for ch in sample if (ord(ch) < 32 and ch not in "\n\r\t") or ch == "\ufffd")
    return bad > max(4, len(sample) * 0.02)


def _file_at(root, sha, path):
    if _sensitive(path):
        raise p.Invalid("该文件可能包含凭证，已拒绝读取")
    entry = _ls_tree(root, sha, path)
    if not entry:
        return {"exists": False, "path": path, "sha": sha, "size": 0, "binary": False,
                "truncated": False, "content": "", "message": "该提交中不存在此文件"}
    mode, typ, obj = entry
    if mode == "120000" or typ == "commit":
        raise p.Invalid("仅支持查看普通文件，不读取符号链接或子模块")
    if typ == "tree":
        raise p.Invalid("该路径是目录，请指定具体文件")
    if typ != "blob":
        raise p.Invalid("该路径不是可查看的普通文件")
    try:
        size = int(p.git(root, "cat-file", "-s", obj, timeout=10))
    except (p.Invalid, OSError, ValueError) as exc:
        raise p.Invalid("无法读取历史文件：" + _clean(exc)) from exc
    if size > MAX_FILE_BYTES:
        return {"exists": True, "path": path, "sha": sha, "size": size, "binary": False,
                "truncated": True, "content": "",
                "message": "文件超过 " + str(MAX_FILE_BYTES // 1000) + " KB，仅显示摘要"}
    try:
        content = p.git(root, "cat-file", "blob", obj, timeout=15, strip=False)
    except (p.Invalid, OSError) as exc:
        raise p.Invalid("无法读取历史文件：" + _clean(exc)) from exc
    if "\x00" in content or _looks_binary(content):
        return {"exists": True, "path": path, "sha": sha, "size": size, "binary": True,
                "truncated": False, "content": "", "message": "二进制文件不支持文本显示"}
    return {"exists": True, "path": path, "sha": sha, "size": size, "binary": False,
            "truncated": False, "content": content, "message": ""}


def _task_root(board, job):
    try:
        work = board.work(job)
    except (p.Invalid, OSError, ValueError):
        return None
    if work.is_symlink() or not work.is_dir() or not _is_repo(work):
        return None
    return work.resolve()


def _source_root(board, project_id, source, project=None, project_root=None, strict=True):
    source = source or "project"
    if source == "project":
        if project_root is None:
            project_root, _ = _project_repo(board, project_id, strict=strict)
        if project_root is None:
            raise p.Invalid("项目绑定的 Git 仓库不可读或已移动")
        return project_root
    if source.startswith("task:"):
        job_id = source[5:]
        with board.lock:
            job = board.jobs.get(job_id)
        if not job or job.get("project", "nexus") != project_id:
            raise p.Invalid("历史版本不属于当前项目")
        root = _task_root(board, job)
        if root is None:
            raise p.Invalid("该历史工作目录已清理或不可读，仅保留需求记录")
        return root
    raise p.Invalid("历史版本来源无效")


def _diff(a, b, path, src_a, src_b, sha_a, sha_b):
    result = {
        "path": path,
        "from": {"source": src_a, "sha": sha_a, "short": sha_a[:8], "exists": a["exists"],
                 "size": a["size"], "binary": a["binary"], "truncated": a["truncated"]},
        "to": {"source": src_b, "sha": sha_b, "short": sha_b[:8], "exists": b["exists"],
               "size": b["size"], "binary": b["binary"], "truncated": b["truncated"]},
        "binary": a["binary"] or b["binary"],
        "truncated": a["truncated"] or b["truncated"],
        "identical": False, "diff": "", "added": 0, "removed": 0, "message": "",
    }
    if result["binary"]:
        result["message"] = "二进制文件不支持文本对比"
        return result
    if result["truncated"]:
        result["message"] = "文件较大，无法在线对比完整内容"
        return result
    if a["exists"] and b["exists"] and a["content"] == b["content"]:
        result["identical"] = True
        result["message"] = "两个版本内容一致"
        return result
    left = a["content"].splitlines() if a["exists"] else []
    right = b["content"].splitlines() if b["exists"] else []
    fromfile = src_a + "@" + sha_a[:8] + ":" + path if a["exists"] else "/dev/null"
    tofile = src_b + "@" + sha_b[:8] + ":" + path if b["exists"] else "/dev/null"
    lines, truncated = [], False
    for line in difflib.unified_diff(left, right, fromfile=fromfile, tofile=tofile, lineterm="", n=3):
        if len(lines) >= MAX_DIFF_LINES:
            truncated = True
            break
        lines.append(line)
    diff = "\n".join(lines)
    if len(diff) > MAX_DIFF_CHARS:
        diff = diff[:MAX_DIFF_CHARS]
        truncated = True
    result["diff"] = diff
    result["added"] = sum(1 for line in lines if line.startswith("+") and not line.startswith("+++"))
    result["removed"] = sum(1 for line in lines if line.startswith("-") and not line.startswith("---"))
    result["truncated"] = truncated
    if not diff and a["exists"] != b["exists"]:
        result["message"] = "该文件仅在一个版本中存在"
    elif not diff:
        result["identical"] = True
        result["message"] = "两个版本内容一致"
    elif not a["exists"] or not b["exists"]:
        result["message"] = "该文件仅在一个版本中存在" + ("，差异较长，已截断显示" if truncated else "")
    else:
        result["message"] = "差异较长，已截断显示" if truncated else "已找到差异"
    return result


def search(board, project_id, query="", path="", ref="", limit=30):
    if not isinstance(project_id, str) or not project_id:
        raise p.Invalid("请选择项目")
    if not isinstance(query, str) or not isinstance(path, str) or not isinstance(ref, str):
        raise p.Invalid("查询条件无效")
    query = query.strip()
    if "\x00" in query:
        raise p.Invalid("关键词无效")
    if len(query) > MAX_QUERY:
        raise p.Invalid("关键词最多 " + str(MAX_QUERY) + " 个字符")
    path_filter = _safe_path(path)
    ref_filter = _safe_ref(ref)
    try:
        count = int(limit)
    except (TypeError, ValueError) as exc:
        raise p.Invalid("结果数量无效") from exc
    count = max(1, min(MAX_RESULTS, count))

    root, project = _project_repo(board, project_id, strict=False)
    refs = _refs(root) if root else []
    head = _head(root) if root else ""
    if head and not any(item["commit"] == head for item in refs):
        refs.append({"full": "HEAD", "name": "HEAD", "commit": head, "type": "head", "subject": ""})
    commits = _log_commits(root, refs, head) if root else []
    refmap = {}
    for item in refs:
        refmap.setdefault(item["commit"], []).append({"name": item["name"], "type": item["type"]})
    if head and head not in refmap:
        refmap[head] = [{"name": "HEAD", "type": "head"}]
    for item in commits:
        item["refs"] = refmap.get(item["sha"], [])
    commit_by_sha = {item["sha"]: item for item in commits}

    raw_terms = [term for term in query.split() if term]
    terms = [term.casefold() for term in raw_terms]
    path_lower = path_filter.casefold()
    ref_lower = ref_filter.casefold()

    def matches_text(text):
        hay = text.casefold()
        return all(term in hay for term in terms)

    def matches_path(files):
        if not path_lower:
            return True
        for name in files:
            low = str(name).casefold()
            if any(ch in path_lower for ch in "*?["):
                if fnmatch.fnmatch(low, path_lower) or fnmatch.fnmatch(low, "*/" + path_lower):
                    return True
            elif path_lower in low:
                return True
        return False

    def matches_ref(names):
        if not ref_lower:
            return True
        return any(ref_lower in str(name).casefold() for name in names)

    ref_scope = None
    if root and ref_lower:
        matching_refs = [item for item in refs if ref_lower in str(item.get("name", "")).casefold()]
        ref_scope = _reachable(root, matching_refs) if matching_refs else set()

    def in_ref_scope(item):
        if ref_scope is None:
            return True
        return item.get("sha") in ref_scope or matches_ref([r["name"] for r in item.get("refs", [])])

    commit_matches = []
    for item in commits:
        names = [r["name"] for r in item.get("refs", [])]
        if not in_ref_scope(item) or not matches_path(item.get("files", [])):
            continue
        hay = " ".join([item["sha"], item["short"], item["author"], item["date"], item["subject"],
                        item.get("body", ""), *names, *item.get("files", [])])
        if terms and not matches_text(hay):
            continue
        commit_matches.append(item)

    # Search changed code content too, so an old fix whose commit message differs
    # from the user's keyword is still discoverable.
    if root and terms and not HEX.fullmatch(query) and len(commit_matches) < count:
        for sha in _content_commits(root, refs, head, raw_terms):
            if any(item["sha"] == sha for item in commit_matches):
                continue
            item = commit_by_sha.get(sha)
            if item is None:
                try:
                    item = _commit_info(root, sha)
                    changed = _files_for(root, sha)
                    item.update(refs=refmap.get(sha, []), files=changed[:MAX_FILES + 1],
                                filesTruncated=len(changed) > MAX_FILES)
                    commit_by_sha[sha] = item
                except p.Invalid:
                    continue
            names = [r["name"] for r in item.get("refs", [])]
            if not in_ref_scope(item) or not matches_path(item.get("files", [])):
                continue
            commit_matches.append(item)
            if len(commit_matches) >= count * 2:
                break

    # A direct commit SHA query can still work when the bounded log omitted it.
    if root and HEX.fullmatch(query):
        try:
            sha = _resolve(root, query)
        except p.Invalid:
            sha = ""
        if sha and sha not in commit_by_sha:
            try:
                info = _commit_info(root, sha)
                files = _files_for(root, sha)
                info.update(refs=refmap.get(sha, []), files=files[:MAX_FILES + 1],
                            filesTruncated=len(files) > MAX_FILES)
                if in_ref_scope(info) and matches_path(info["files"]):
                    commit_matches.insert(0, info)
                    commit_by_sha[sha] = info
            except p.Invalid:
                pass

    with board.lock:
        jobs = list(board.jobs.values())

    matched_keys = {(item.get("source", "project"), item["sha"]) for item in commit_matches}
    extra_commits, task_rows = [], []
    for job in jobs:
        if job.get("project", "nexus") != project_id:
            continue
        files = [str(name) for name in (job.get("files") or []) if isinstance(name, str)]
        branch = str(job.get("branch") or "")
        names = [branch] if branch else []
        hay = " ".join(str(value) for value in [
            job.get("id", ""), job.get("title", ""), job.get("request", ""), job.get("summary", ""),
            job.get("state", ""), job.get("area", ""), branch, job.get("sha", ""), job.get("base", ""),
            *files, *(job.get("feedback") or []), *(job.get("notes") or []),
            *(job.get("steps") or []), *(job.get("checks") or []),
        ])
        if not matches_text(hay):
            continue
        if path_lower and not matches_path(files) and not (not files and path_lower in hay.casefold()):
            continue
        if ref_lower and not matches_ref(names):
            continue
        sha = str(job.get("sha") or "")
        entry = {
            "id": job.get("id", ""), "title": job.get("title", ""), "state": job.get("state", ""),
            "branch": branch, "base": job.get("base", ""), "sha": sha,
            "files": files[:MAX_FILES], "updated": job.get("updated", ""),
            "created": job.get("created", ""), "request": str(job.get("request") or "")[:400],
            "summary": str(job.get("summary") or "")[:400], "available": False, "source": "",
            "short": sha[:8], "note": "",
        }
        task_info = {"id": job.get("id", ""), "title": job.get("title", ""), "state": job.get("state", "")}
        if sha:
            if sha in commit_by_sha:
                item = commit_by_sha[sha]
                entry.update(available=True, source="project", short=item["short"])
                if not item.get("task"):
                    item["task"] = task_info
                if branch and not any(r["name"] == branch for r in item.get("refs", [])):
                    item["refs"].append({"name": branch, "type": "branch"})
                if (item.get("source", "project"), item["sha"]) not in matched_keys:
                    extra_commits.append(item)
            else:
                found = False
                if root:
                    try:
                        resolved = _resolve(root, sha)
                        info = _commit_info(root, resolved)
                        changed = _files_for(root, resolved)
                        info.update(refs=[{"name": branch, "type": "branch"}] if branch else [],
                                    files=changed[:MAX_FILES + 1], filesTruncated=len(changed) > MAX_FILES,
                                    task=task_info)
                        extra_commits.append(info)
                        commit_by_sha[resolved] = info
                        entry.update(available=True, source="project", sha=resolved, short=resolved[:8])
                        found = True
                    except p.Invalid:
                        pass
                if not found:
                    work = _task_root(board, job)
                    if work:
                        try:
                            resolved = _resolve(work, sha)
                            info = _commit_info(work, resolved)
                            changed = _files_for(work, resolved, str(job.get("base") or ""))
                            info.update(refs=[{"name": branch, "type": "branch"}] if branch else [],
                                        files=changed[:MAX_FILES + 1], filesTruncated=len(changed) > MAX_FILES,
                                        source="task:" + str(job.get("id", "")), task=task_info)
                            extra_commits.append(info)
                            entry.update(available=True, source="task:" + str(job.get("id", "")),
                                         sha=resolved, short=resolved[:8])
                            found = True
                        except p.Invalid:
                            pass
                if not found:
                    entry["note"] = "历史工作目录已清理或找不到对应提交，仅保留需求记录"
        else:
            entry["note"] = "该需求尚无代码提交" if job.get("state") not in ("archived", "cancelled") else "旧记录缺少提交信息，仅保留需求记录"
        task_rows.append(entry)

    combined, seen = [], set()
    for item in [*extra_commits, *commit_matches]:
        key = (item.get("source", "project"), item["sha"])
        if key in seen:
            continue
        seen.add(key)
        row = {key_: item.get(key_) for key_ in ("source", "sha", "short", "author", "date", "subject", "task") if key_ in item}
        row["refs"] = [{"name": r.get("name", ""), "type": r.get("type", "")} for r in item.get("refs", [])[:12]]
        row["files"] = list(item.get("files", []))[:MAX_FILES]
        row["filesTruncated"] = bool(item.get("filesTruncated")) or len(item.get("files", [])) > MAX_FILES
        combined.append(row)
    if root:
        for row in combined:
            if not row["refs"] and row.get("source", "project") == "project":
                row["refs"] = _containing_refs(root, row["sha"])

    truncated = len(combined) > count or len(task_rows) > count or (root is not None and len(commits) >= MAX_COMMITS)
    if root is None:
        message = "该项目未绑定可读的 Git 仓库，仅显示工作台历史需求记录"
    elif not combined and not task_rows:
        message = "没有找到匹配的历史代码"
    elif truncated:
        message = "结果较多，仅显示前 " + str(count) + " 条，请补充关键词、路径或分支"
    else:
        message = ""
    return {
        "project": {"id": project_id, "name": project.get("name", ""), "repo": str(root) if root else ""},
        "query": query, "path": path_filter, "ref": ref_filter,
        "commits": combined[:count], "tasks": task_rows[:count],
        "total": {"commits": len(combined), "tasks": len(task_rows)},
        "truncated": truncated, "message": message,
    }


def file(board, project_id, source, sha, path):
    project_root, project = _project_repo(board, project_id, strict=False)
    src = source or "project"
    root = _source_root(board, project_id, src, project=project, project_root=project_root)
    resolved = _resolve(root, sha)
    rel = _safe_path(path)
    if not rel:
        raise p.Invalid("请填写要查看的文件路径")
    info = _file_at(root, resolved, rel)
    return {"project": project_id, "source": src, "sha": resolved, "short": resolved[:8],
            "path": rel, **info}


def compare(board, project_id, from_source, from_sha, to_source, to_sha, path):
    project_root, project = _project_repo(board, project_id, strict=False)
    rel = _safe_path(path)
    if not rel:
        raise p.Invalid("请填写要对比的文件路径")
    if _sensitive(rel):
        raise p.Invalid("该文件可能包含凭证，已拒绝读取")
    src_a, src_b = from_source or "project", to_source or "project"
    root_a = _source_root(board, project_id, src_a, project=project, project_root=project_root)
    root_b = _source_root(board, project_id, src_b, project=project, project_root=project_root)
    sha_a, sha_b = _resolve(root_a, from_sha), _resolve(root_b, to_sha)
    a, b = _file_at(root_a, sha_a, rel), _file_at(root_b, sha_b, rel)
    if not a["exists"] and not b["exists"]:
        raise p.Invalid("两个版本中都不存在该文件")
    result = _diff(a, b, rel, src_a, src_b, sha_a, sha_b)
    result["project"] = project_id
    return result


def ai_context(board, project_id, job, limit=4):
    """Compact, read-only historical references injected into task prompts."""
    try:
        root, project = _project_repo(board, project_id, strict=False)
    except p.Invalid:
        return {}
    if root is None:
        return {}
    limit = max(1, min(6, int(limit)))
    texts = [job.get("title") or ""]
    feedback = job.get("feedback") or []
    if feedback:
        texts.append(str(feedback[-1]))
    texts.append(job.get("request") or "")
    texts.extend(str(item) for item in (job.get("steps") or [])[:2])
    texts.append(str(job.get("diagnostic") or job.get("error") or ""))
    tokens = []
    for value in texts:
        for match in re.findall(r"[A-Za-z0-9_][A-Za-z0-9_./-]{2,}|[\u4e00-\u9fff]{2,6}", str(value)):
            token = match.strip("._-/")
            if len(token) >= 2 and token not in tokens:
                tokens.append(token)
    for name in job.get("files") or []:
        if isinstance(name, str) and name and name not in tokens:
            tokens.insert(0, name)
    tokens = tokens[:5]

    candidates, seen = [], set()

    def add(result):
        for item in result.get("commits", []):
            key = (item.get("source", "project"), item.get("sha", ""))
            if item.get("sha") and key not in seen:
                seen.add(key)
                candidates.append(item)
        for item in result.get("tasks", []):
            if item.get("available") and item.get("sha"):
                key = (item.get("source", "project"), item["sha"])
                if key not in seen:
                    seen.add(key)
                    candidates.append({
                        "source": item.get("source", "project"), "sha": item["sha"],
                        "short": item.get("short", item["sha"][:8]), "subject": item.get("title", ""),
                        "refs": [{"name": item.get("branch", "")}] if item.get("branch") else [],
                        "files": item.get("files", []),
                        "task": {"id": item.get("id", ""), "title": item.get("title", "")},
                    })

    for token in tokens:
        try:
            add(search(board, project_id, query=token, limit=limit))
        except p.Invalid:
            continue
        if len(candidates) >= limit:
            break
    if not candidates:
        try:
            add(search(board, project_id, query="", limit=limit))
        except p.Invalid:
            pass

    entries = []
    for item in candidates[:limit]:
        try:
            source = item.get("source", "project")
            repo = _source_root(board, project_id, source, project=project, project_root=root)
            sha = _resolve(repo, item.get("sha", ""))
            files = [name for name in item.get("files", []) if not _sensitive(name)]
            if not files:
                continue
            chosen = next((name for name in files if any(token.casefold() in name.casefold() for token in tokens)), files[0])
            parent = _parent(repo, sha)
            if parent:
                before, after = _file_at(repo, parent, chosen), _file_at(repo, sha, chosen)
                detail = _diff(before, after, chosen, source, source, parent, sha)
                snippet = detail.get("diff", "") or ""
                note = detail.get("message", "")
            else:
                current = _file_at(repo, sha, chosen)
                snippet = current.get("content", "") or ""
                note = current.get("message", "")
            snippet = p.clean(snippet)[:1400]
            if not snippet:
                continue
            refs = [str(ref.get("name", "")) for ref in item.get("refs", []) if ref.get("name")]
            task = item.get("task") or {}
            task_label = (str(task.get("id", "")) + " " + str(task.get("title", ""))).strip()
            entries.append({"提交": sha[:12], "分支": "、".join(refs[:4]) or "未关联分支",
                            "需求": task_label[:120], "说明": str(item.get("subject", ""))[:160],
                            "文件": chosen, "差异": snippet, "备注": note})
        except (p.Invalid, OSError, ValueError):
            continue
    if not entries:
        return {}
    return {"说明": "以下内容来自当前项目的历史 Git 与历次需求，仅供只读参考。引用时请注明提交号或分支，不要回退或覆盖已有修复。",
            "匹配": entries}
