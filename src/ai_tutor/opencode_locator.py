"""Find the `opencode` executable, also when the program was started from a shell that does not have it on PATH.

The classic case: `opencode` was installed with npm under nvm (`~/.nvm/versions/node/<version>/bin/opencode`), which is on
PATH only in shells that loaded nvm; a service, cron job or a plain terminal does not have it.

Search order (first hit wins):
  1. AI_TUTOR_OPENCODE_BIN. When it is set it is the ONLY candidate: a wrong value is reported, never silently ignored.
  2. PATH
  3. the usual install folders: ~/.opencode/bin, ~/.local/bin, /usr/local/bin, /opt/homebrew/bin, ~/.volta/bin,
     ~/.bun/bin, ~/.npm-global/bin, pnpm ($PNPM_HOME, ~/.local/share/pnpm), asdf shims
  4. nvm: $NVM_BIN, then <$NVM_DIR or ~/.nvm>/versions/node/*/bin, newest version first
  5. fnm: <$FNM_DIR, ~/.local/share/fnm, ~/.fnm>/aliases/default/bin and node-versions/*/installation/bin, newest first

`python -m ai_tutor.opencode_locator` prints the result (--path: only the path; exit 1 when not found). Used by
scripts/install-service.sh so the systemd unit's PATH gets the folder of the binary (node lives next to it under nvm).
Standard library only.
"""
from __future__ import annotations

import os
import re
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping

NAME = "opencode"
SYSTEM_DIRS = (Path("/usr/local/bin"), Path("/opt/homebrew/bin"))      # (tests point these at a temp folder)
NOT_FOUND_HINT = ("not found on PATH or in the usual places - set AI_TUTOR_OPENCODE_BIN=/full/path/to/opencode "
                  "(find it with `command -v opencode` in a shell where it works)")


@dataclass
class Lookup:
    path: str | None = None
    method: str | None = None          # "AI_TUTOR_OPENCODE_BIN" | "PATH" | "known folder" | "nvm" | "fnm" | "asdf" ...
    problem: str | None = None         # AI_TUTOR_OPENCODE_BIN is set but unusable
    searched: list[str] = field(default_factory=list)

    @property
    def found(self) -> bool:
        return self.path is not None

    def message(self) -> str:
        """One line, for the --check row and for error messages."""
        if self.path:
            return f"found via {self.method}: {self.path}"
        if self.problem:
            return self.problem
        return f"{NOT_FOUND_HINT}. Searched: " + "; ".join(self.searched)


def _executable(p: Path) -> bool:
    try:
        return p.is_file() and os.access(p, os.X_OK)
    except OSError:
        return False


def _version_key(name: str) -> tuple:
    m = re.match(r"v?(\d+)(?:\.(\d+))?(?:\.(\d+))?", name)
    return (1, int(m.group(1)), int(m.group(2) or 0), int(m.group(3) or 0)) if m else (0, 0, 0, 0)


def _version_dirs(root: Path) -> list[Path]:
    """Sub-folders of `root` named like versions, newest first (v22.3.0 before v20.1.0; v20.10 before v20.9)."""
    try:
        kids = [p for p in root.iterdir() if p.is_dir()]
    except OSError:
        return []
    return sorted(kids, key=lambda p: (_version_key(p.name), p.name), reverse=True)


def _short(p: Path | str, home: Path | None) -> str:
    s = str(p)
    if home is not None:
        h = str(home).rstrip("/")
        if h and (s == h or s.startswith(h + "/")):
            return "~" + s[len(h):]
    return s


def _candidates(environ: Mapping[str, str], home: Path | None):
    """Yield (method, label, [folders]) in search order."""
    def h(*parts: str) -> Path | None:
        return home.joinpath(*parts) if home is not None else None

    plain = [h(".opencode", "bin"), h(".local", "bin"), *SYSTEM_DIRS, h(".volta", "bin"), h(".bun", "bin"), h(".npm-global", "bin"),
             Path(environ["PNPM_HOME"]) if environ.get("PNPM_HOME") else None, h(".local", "share", "pnpm")]
    yield "known folder", None, [p for p in plain if p is not None]
    asdf = [Path(environ["ASDF_DATA_DIR"]) / "shims"] if environ.get("ASDF_DATA_DIR") else []
    if h(".asdf", "shims") is not None:
        asdf.append(h(".asdf", "shims"))
    yield "asdf", None, asdf

    # nvm: the active shell's bin dir first, then every installed version, newest first
    nvm_bin = [Path(environ["NVM_BIN"])] if environ.get("NVM_BIN") else []
    xdg = Path(environ["XDG_CONFIG_HOME"]) if environ.get("XDG_CONFIG_HOME") else h(".config")
    roots: list[Path] = []
    for r in (Path(environ["NVM_DIR"]) if environ.get("NVM_DIR") else None, h(".nvm"),
              xdg / "nvm" if xdg is not None else None):
        if r is not None and r not in roots:
            roots.append(r)
    versions = [v / "bin" for r in roots for v in _version_dirs(r / "versions" / "node")]
    shown = _short(roots[0] / "versions" / "node" / "*" / "bin", home) if roots else "~/.nvm/versions/node/*/bin"
    yield "nvm", f"nvm: {shown}", nvm_bin + versions

    froots: list[Path] = []
    for r in (Path(environ["FNM_DIR"]) if environ.get("FNM_DIR") else None, h(".local", "share", "fnm"), h(".fnm")):
        if r is not None and r not in froots:
            froots.append(r)
    fnm = [r / "aliases" / "default" / "bin" for r in froots]
    fnm += [v / "installation" / "bin" for r in froots for v in _version_dirs(r / "node-versions")]
    yield "fnm", None, fnm


def locate(explicit: str | None = None, environ: Mapping[str, str] | None = None, home: Path | None = None) -> Lookup:
    """`explicit` = the value of AI_TUTOR_OPENCODE_BIN (already ~/$HOME-expanded) or None."""
    environ = os.environ if environ is None else environ
    if home is None:
        try:
            home = Path(environ["HOME"]) if environ.get("HOME") else Path.home()
        except RuntimeError:
            home = None

    if explicit:
        p = Path(explicit)
        if _executable(p):
            return Lookup(str(p), "AI_TUTOR_OPENCODE_BIN", searched=[f"AI_TUTOR_OPENCODE_BIN={explicit}"])
        if p.is_dir():
            why = "it is a folder; give the path of the opencode file itself"
        elif p.exists():
            why = f"not executable; run: chmod +x {p}"
        else:
            why = "it does not exist"
        return Lookup(problem=f"AI_TUTOR_OPENCODE_BIN points to a missing/non-executable file: {explicit} ({why}). "
                              "Fix it, or unset it to let the program search PATH and the usual places.",
                      searched=[f"AI_TUTOR_OPENCODE_BIN={explicit}"])

    searched = ["PATH"]
    found = shutil.which(NAME, path=environ.get("PATH", "") or None) if environ.get("PATH") else None
    if found:
        return Lookup(found, "PATH", searched=searched)
    for method, label, folders in _candidates(environ, home):
        seen: set[Path] = set()
        for d in folders:
            if d in seen:
                continue
            seen.add(d)
            cand = d / NAME
            if _executable(cand):
                return Lookup(str(cand), method, searched=searched)
        if method == "nvm":
            vers = list(dict.fromkeys(d.parent.name for d in folders
                                      if d.name == "bin" and d.parent.parent.name == "node"))
            searched.append(f"{label} ({', '.join(vers) if vers else 'no versions installed'})")
        elif method == "known folder":
            searched.extend(_short(d, home) for d in folders)
        elif folders:
            searched.append(f"{method}: " + ", ".join(_short(d, home) for d in folders[:3]) +
                            (" ..." if len(folders) > 3 else ""))
    return Lookup(searched=searched)


def main(argv: list[str] | None = None) -> int:
    from . import config
    args = list(sys.argv[1:] if argv is None else argv)
    only_path = "--path" in args
    lk = locate(config.OPENCODE_BIN)
    if only_path:
        if lk.path:
            print(lk.path)
        else:
            print(lk.message(), file=sys.stderr)
        return 0 if lk.path else 1
    print(f"opencode binary: {lk.message()}")
    return 0 if lk.path else 1


if __name__ == "__main__":
    raise SystemExit(main())
