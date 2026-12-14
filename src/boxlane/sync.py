"""Shared workspace sync, lockfile-hash auto-install wrapper, and artifact pull-back utilities.

All remote providers share this single implementation instead of duplicating 400+ lines of
tarball packing, rsync preservation, and dependency-install scripting in each runner.
"""
from __future__ import annotations

import hashlib
import io
import os
import pathlib
import re
import shlex
import shutil
import subprocess
import tarfile
import tempfile
import zlib

EXCLUDED_DIRS = frozenset({
    ".git",
    "node_modules",
    ".venv",
    "venv",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".next",
    ".nuxt",
    ".svelte-kit",
    ".turbo",
    ".parcel-cache",
    "dist",
    "out",
    "target",
    "coverage",
    "test-results",
    "playwright-report",
    ".cache",
})


def slugify_project(workdir: pathlib.Path) -> str:
    resolved = str(workdir.resolve())
    base = re.sub(r"[^a-zA-Z0-9._-]+", "-", workdir.name).strip("-") or "proj"
    short_hash = hashlib.sha1(resolved.encode("utf-8")).hexdigest()[:8]
    return f"{base[:36]}-{short_hash}"


def _has_git_ancestor(workdir: pathlib.Path) -> bool:
    cur = workdir.resolve()
    for candidate in (cur, *cur.parents):
        if (candidate / ".git").exists():
            return True
    return False


def _is_within(path: pathlib.Path, root: pathlib.Path) -> bool:
    try:
        return path.resolve().is_relative_to(root)
    except (OSError, RuntimeError):
        return False


def collect_workspace_files(workdir: pathlib.Path, extra_includes: list[str] | None = None) -> list[str]:
    """Return relative file paths to sync (git-aware when inside a repo, excluding heavy caches)."""
    rels: list[str] = []
    seen: set[str] = set()
    used_git = False
    workdir_res = workdir.resolve()

    if _has_git_ancestor(workdir_res) or os.environ.get("GIT_DIR"):
        try:
            proc = subprocess.run(
                ["git", "-C", str(workdir), "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
                capture_output=True,
                timeout=20,
                check=False,
            )
            if proc.returncode == 0 and isinstance(proc.stdout, (bytes, bytearray)):
                used_git = True
                for raw in proc.stdout.split(b"\0"):
                    if not raw:
                        continue
                    rel = raw.decode("utf-8", errors="surrogateescape")
                    parts = pathlib.Path(rel).parts
                    if any(p in EXCLUDED_DIRS for p in parts) or ".." in parts:
                        continue
                    full = workdir / rel
                    if full.is_symlink():
                        if not _is_within(full, workdir_res):
                            continue
                    elif not full.is_file() or not _is_within(full, workdir_res):
                        continue
                    if rel not in seen:
                        seen.add(rel)
                        rels.append(rel)
        except Exception:
            used_git = False

    if not used_git:
        for root, dirs, files in os.walk(workdir_res):
            dirs[:] = [
                d for d in dirs
                if d not in EXCLUDED_DIRS and not (pathlib.Path(root) / d).is_symlink()
            ]
            rel_root = pathlib.Path(root).relative_to(workdir_res)
            for fname in files:
                fpath = pathlib.Path(root) / fname
                if fpath.is_symlink():
                    if not _is_within(fpath, workdir_res):
                        continue
                elif not fpath.is_file():
                    continue
                rel = str(rel_root / fname) if str(rel_root) != "." else fname
                if rel not in seen:
                    seen.add(rel)
                    rels.append(rel)

    for inc in extra_includes or []:
        inc_clean = inc.strip()
        while inc_clean.startswith("./"):
            inc_clean = inc_clean[2:]
        inc_clean = inc_clean.rstrip("/")
        if not inc_clean or inc_clean == ".":
            continue
        target = workdir / inc_clean
        try:
            target_res = target.resolve()
        except (OSError, RuntimeError):
            continue
        if not target_res.is_relative_to(workdir_res):
            continue
        if target.is_symlink():
            try:
                link_parent_res = target.parent.resolve()
            except (OSError, RuntimeError):
                continue
            if not link_parent_res.is_relative_to(workdir_res):
                continue
            rel = str((link_parent_res / target.name).relative_to(workdir_res))
            if rel not in seen:
                seen.add(rel)
                rels.append(rel)
        elif target_res.is_file():
            rel = str(target_res.relative_to(workdir_res))
            if rel not in seen:
                seen.add(rel)
                rels.append(rel)
        elif target_res.is_dir():
            if target_res == workdir_res:
                continue
            for root, dirs, files in os.walk(target_res):
                dirs[:] = [d for d in dirs if not (pathlib.Path(root) / d).is_symlink()]
                rel_root = pathlib.Path(root).relative_to(workdir_res)
                for fname in files:
                    fpath = pathlib.Path(root) / fname
                    if fpath.is_symlink():
                        if not _is_within(fpath, workdir_res):
                            continue
                    elif not fpath.is_file():
                        continue
                    rel = str(rel_root / fname)
                    if rel not in seen:
                        seen.add(rel)
                        rels.append(rel)

    return rels


def build_sync_tarball(workdir: pathlib.Path, extra_includes: list[str] | None = None) -> tuple[str, int, int]:
    """Create a gzip tarball of the workspace on disk. Returns (tar_path, file_count, size_bytes)."""
    files = collect_workspace_files(workdir, extra_includes=extra_includes)
    fd, tar_path = tempfile.mkstemp(prefix="boxlane-sync-", suffix=".tar.gz")
    os.close(fd)
    with tarfile.open(tar_path, "w:gz", compresslevel=5) as tf:
        for rel in files:
            full = workdir / rel
            if full.exists() or full.is_symlink():
                tf.add(str(full), arcname=rel, recursive=False)
    size = os.path.getsize(tar_path)
    return tar_path, len(files), size


def build_sync_tar_bytes(workdir: pathlib.Path, extra_includes: list[str] | None = None) -> tuple[bytes, int]:
    """Build an in-memory gzip tarball of the workspace. Returns (bytes, file_count)."""
    files = collect_workspace_files(workdir, extra_includes=extra_includes)
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz", compresslevel=5) as tf:
        for rel in files:
            full = workdir / rel
            if full.exists() or full.is_symlink():
                tf.add(str(full), arcname=rel, recursive=False)
    return buf.getvalue(), len(files)


def build_sync_extract_cmd(remote_dir: str, *, tar_path: str | None = None) -> str:
    """Build a POSIX shell command that extracts a sync tarball into `remote_dir`.

    Always preserves `node_modules`, `.venv`, `.boxlane-node-hash`, and `.boxlane-py-hash`
    across repeated syncs (falling back cleanly to `cp -a` if `rsync` is absent) and cleans
    up temporary extraction directories (and `tar_path`, when provided).
    """
    clean_dir = remote_dir.rstrip("/") or "/"
    dest_dir = clean_dir if clean_dir == "/" else f"{clean_dir}/"
    q_dir = shlex.quote(clean_dir)
    q_dest = shlex.quote(dest_dir)
    if tar_path:
        q_tar = shlex.quote(tar_path)
        setup = f"_tmp=''; _tar={q_tar}; trap 'if [ -n \"$_tmp\" ]; then rm -rf \"$_tmp\"; fi; rm -f \"$_tar\"' EXIT"
        tar_arg = '"$_tar"'
    else:
        setup = "_tmp=''; trap 'if [ -n \"$_tmp\" ]; then rm -rf \"$_tmp\"; fi' EXIT"
        tar_arg = "-"
    return (
        f"( {setup}; _tmp=$(mktemp -d) && mkdir -p {q_dir} && tar -xzf {tar_arg} -C \"$_tmp\" && "
        f"if command -v rsync >/dev/null 2>&1; then "
        f"rsync -a --checksum --delete --exclude node_modules --exclude .venv --exclude .boxlane-node-hash --exclude .boxlane-py-hash \"$_tmp/\" {q_dest}; "
        f"else cp -a \"$_tmp/.\" {q_dest}; fi )"
    )


def build_remote_exec_script(
    remote_dir: str,
    user_cmd: str,
    *,
    install_mode: str = "auto",
    is_browser: bool = False,
    extra_env: list[str] | None = None,
    cache_root: str = "/srv/caches",
    playwright_path: str = "/opt/ms-playwright",
) -> str:
    """Generate a POSIX bash script that sets caches, auto-installs deps when lockfiles change, and runs `user_cmd`."""
    lines = [
        "set -uo pipefail",
        f"mkdir -p {shlex.quote(remote_dir)} && cd {shlex.quote(remote_dir)}",
        f"export PLAYWRIGHT_BROWSERS_PATH=${{PLAYWRIGHT_BROWSERS_PATH:-{shlex.quote(playwright_path)}}}",
        f"export PNPM_STORE_DIR=${{PNPM_STORE_DIR:-{shlex.quote(cache_root + '/pnpm')}}}",
        f"export npm_config_cache=${{npm_config_cache:-{shlex.quote(cache_root + '/npm')}}}",
        f"export UV_CACHE_DIR=${{UV_CACHE_DIR:-{shlex.quote(cache_root + '/uv')}}}",
        f"export BUN_INSTALL_CACHE_DIR=${{BUN_INSTALL_CACHE_DIR:-{shlex.quote(cache_root + '/bun')}}}",
        "export CI=1 NEXT_TELEMETRY_DISABLED=1",
        "export PATH=\"$HOME/.local/bin:$HOME/.bun/bin:/usr/local/bin:$PATH\"",
        "if [ -x /usr/local/bin/chromium ]; then export CHROME_PATH=/usr/local/bin/chromium CHROMIUM_PATH=/usr/local/bin/chromium PUPPETEER_EXECUTABLE_PATH=/usr/local/bin/chromium; fi",
    ]
    if is_browser:
        lines.append("export PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1")

    for kv in extra_env or []:
        if "=" in kv:
            k, v = kv.split("=", 1)
            if re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", k):
                lines.append(f"export {k}={shlex.quote(v)}")

    if install_mode in ("auto", "always"):
        force_flag = "1" if install_mode == "always" else "0"
        lines.append(
            f"""
_bl_sha256() {{
  if command -v sha256sum >/dev/null 2>&1; then
    sha256sum ${{1+"$@"}} | awk '{{print $1}}'
  elif command -v shasum >/dev/null 2>&1; then
    shasum -a 256 ${{1+"$@"}} | awk '{{print $1}}'
  elif command -v openssl >/dev/null 2>&1; then
    openssl dgst -sha256 ${{1+"$@"}} 2>/dev/null | awk '{{print $NF}}' || true
  else
    true
  fi
}}
_bl_force={force_flag}
if [ -f package.json ]; then
  _bl_lock_hash=$(cat package.json pnpm-lock.yaml package-lock.json yarn.lock bun.lock bun.lockb 2>/dev/null | _bl_sha256)
  if [ "$_bl_force" = "1" ] || [ ! -d node_modules ] || [ "$(cat .boxlane-node-hash 2>/dev/null || true)" != "$_bl_lock_hash" ]; then
    if [ -f pnpm-lock.yaml ] && command -v pnpm >/dev/null 2>&1; then
      pnpm install --frozen-lockfile || pnpm install
    elif [ -f bun.lock ] || [ -f bun.lockb ]; then
      if command -v bun >/dev/null 2>&1; then bun install --frozen-lockfile || bun install; else npm install; fi
    elif [ -f yarn.lock ] && command -v yarn >/dev/null 2>&1; then
      yarn install --frozen-lockfile || yarn install
    elif [ -f package-lock.json ]; then
      npm ci || npm install
    else
      npm install
    fi && printf '%s' "$_bl_lock_hash" > .boxlane-node-hash
  fi
fi
if [ -f pyproject.toml ] || [ -f requirements.txt ]; then
  _bl_py_hash=$(cat pyproject.toml uv.lock requirements.txt 2>/dev/null | _bl_sha256)
  if [ "$_bl_force" = "1" ] || [ ! -d .venv ] || [ "$(cat .boxlane-py-hash 2>/dev/null || true)" != "$_bl_py_hash" ]; then
    if command -v uv >/dev/null 2>&1; then
      if [ -f uv.lock ]; then
        uv sync --frozen || uv sync
      elif [ -f pyproject.toml ]; then
        uv venv -q .venv && uv pip install --python .venv/bin/python -e .
      elif [ -f requirements.txt ]; then
        uv venv -q .venv && uv pip install --python .venv/bin/python -r requirements.txt
      fi && printf '%s' "$_bl_py_hash" > .boxlane-py-hash
    fi
  fi
  if [ -d .venv/bin ]; then export PATH="$PWD/.venv/bin:$PATH"; fi
fi
""".strip()
        )

    lines.append("set +u +o pipefail")
    lines.append(user_cmd)
    return "\n".join(lines) + "\n"


def parse_pull_specs(pull_args: list[str] | None) -> list[tuple[str, str]]:
    """Parse `--pull REMOTE_REL[:LOCAL_PATH]` specs into (remote_rel, local_path) pairs."""
    out: list[tuple[str, str]] = []
    for spec in pull_args or []:
        s = spec.strip()
        if not s:
            continue
        if ":" in s:
            remote_rel, local_dst = s.split(":", 1)
        else:
            remote_rel, local_dst = s, s
        out.append((remote_rel.strip(), local_dst.strip()))
    return out


def build_pull_pack_cmd(remote_dir: str, specs: list[tuple[str, str]], *, base64_output: bool = False) -> str:
    """Build a POSIX shell command that archives requested remote paths into a tar.gz (optionally base64-encoded)."""
    setup = "_ptmp=''; trap 'if [ -n \"$_ptmp\" ]; then rm -rf \"$_ptmp\"; fi' EXIT"
    parts = [f"cd {shlex.quote(remote_dir)}", "_ptmp=$(mktemp -d)"]
    for idx, (remote_rel, _) in enumerate(specs):
        q_rel = shlex.quote(remote_rel)
        parts.append(f"if [ -e {q_rel} ]; then cp -a {q_rel} \"$_ptmp/pull_{idx}\"; fi")
    if base64_output:
        parts.append("tar -czf - -C \"$_ptmp\" . | base64 | tr -d '\\r\\n'")
    else:
        parts.append("tar -czf - -C \"$_ptmp\" .")
    return f"( {setup}; " + " && ".join(parts) + " )"


def unpack_pull_base64(b64_text: str, dest_root: pathlib.Path, specs: list[tuple[str, str]]) -> int:
    """Decode base64-encoded pull tarball and extract safely into local destinations."""
    import base64
    raw_text = "".join((b64_text or "").split())
    if not raw_text:
        return 0
    try:
        tar_bytes = base64.b64decode(raw_text, validate=False)
    except Exception:
        return 0
    return unpack_pull_tar(tar_bytes, dest_root, specs)


def unpack_pull_tar(tar_bytes: bytes, dest_root: pathlib.Path, specs: list[tuple[str, str]]) -> int:
    """Safely extract pulled artifact tarball (matching pull_0, pull_1, ... archive entries) into local destinations."""
    extracted = 0
    if not tar_bytes:
        return 0
    dest_root_res = dest_root.resolve()
    with tempfile.TemporaryDirectory(prefix="boxlane-pull-") as tmpdir:
        tmp = pathlib.Path(tmpdir)
        try:
            with tarfile.open(fileobj=io.BytesIO(tar_bytes), mode="r:gz") as tf:
                for member in tf.getmembers():
                    # Prevent path traversal
                    mpath = pathlib.Path(member.name)
                    if mpath.is_absolute() or ".." in mpath.parts:
                        continue
                    try:
                        tf.extract(member, path=tmp, filter="data")
                    except (tarfile.FilterError, tarfile.TarError, EOFError, OSError, zlib.error):
                        continue
        except (tarfile.TarError, EOFError, OSError, zlib.error):
            return 0
        for idx, (_remote_rel, local_dst) in enumerate(specs):
            src = tmp / f"pull_{idx}"
            if src.is_symlink() or not src.exists():
                continue
            raw_dst = (local_dst or "").strip()
            if not raw_dst:
                continue
            dst = pathlib.Path(raw_dst)
            is_abs = dst.is_absolute()
            if not is_abs:
                candidate = dest_root / dst
                if not _is_within(candidate, dest_root_res):
                    continue
                dst = candidate
            if src.is_dir():
                if dst.is_symlink():
                    if not is_abs:
                        continue
                    dst.unlink()
                dst.mkdir(parents=True, exist_ok=True)
                for root, dirs, files in os.walk(src):
                    dirs[:] = [d for d in dirs if not (pathlib.Path(root) / d).is_symlink()]
                    rel_root = pathlib.Path(root).relative_to(src)
                    target_dir = dst / rel_root
                    if not is_abs and not _is_within(target_dir, dest_root_res):
                        continue
                    target_dir.mkdir(parents=True, exist_ok=True)
                    for fname in files:
                        sfile = pathlib.Path(root) / fname
                        if sfile.is_symlink() or not sfile.is_file():
                            continue
                        dfile = target_dir / fname
                        if dfile.is_symlink():
                            if not is_abs and not _is_within(dfile, dest_root_res):
                                continue
                            dfile.unlink()
                        if not is_abs and not _is_within(dfile, dest_root_res):
                            continue
                        shutil.copyfile(sfile, dfile)
                        extracted += 1
            elif src.is_file():
                if not is_abs and not _is_within(dst, dest_root_res):
                    continue
                dst.parent.mkdir(parents=True, exist_ok=True)
                if dst.is_symlink():
                    dst.unlink()
                shutil.copyfile(src, dst)
                extracted += 1
    return extracted
