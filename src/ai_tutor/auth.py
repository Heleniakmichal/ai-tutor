"""Password sign-in: policy, salted memory-hard hash, the state files, and the brute-force throttle.

WHY a password at all: typing a 43-character random token on a phone is miserable, so the owner picks a passphrase
instead. The long token stays valid as a fallback (and for old links); both give the same cookie session.

WHAT is stored (never the plaintext, never in .env / the environment):
  <state>/voice-call-password       one line  `scrypt$v=1$n=32768,r=8,p=1$<salt b64url>$<hash b64url>`   (0600, atomic)
  <state>/voice-call-cookie-epoch   random hex; rewritten by --set-password / --clear-password. The session cookie is
                                    HMAC(token, label + epoch), so every password change signs out every browser.

KDF: hashlib.scrypt (stdlib, memory hard, no new dependency). Defaults N=2**15, r=8, p=1 -> 32 MiB, ~0.1 s on the
4-core dev box (measured: 2**16 is ~0.2 s, 2**17 ~0.4 s). The parameters and the 16-byte salt are stored in the file,
so a later change of the defaults never locks anyone out. Verification caps what a file can ask for (MAX_*), so a
corrupt file cannot make the server allocate gigabytes.

Throttle: see AttemptThrottle. The KDF itself is never a DoS lever: at most MAX_CONCURRENT_KDF run at once (the
server answers 429 when they are busy) and a locked-out client never reaches the KDF.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import math
import secrets
import threading
import time
import unicodedata
from dataclasses import dataclass
from pathlib import Path

PASSWORD_FILE = "voice-call-password"
EPOCH_FILE = "voice-call-cookie-epoch"

# ---- KDF -------------------------------------------------------------------------------------------------
SCRYPT_N = 2 ** 15
SCRYPT_R = 8
SCRYPT_P = 1
SALT_LEN = 16
DKLEN = 32
# hard caps for parameters read FROM a file (a corrupt/hostile file must not trigger a huge allocation)
MAX_N = 2 ** 18
MAX_R = 16
MAX_P = 4
MAX_CONCURRENT_KDF = 2          # at most 64 MiB of scrypt memory in flight with the defaults

# ---- policy ----------------------------------------------------------------------------------------------
MIN_LEN = 12
MAX_LEN = 256
MIN_DISTINCT = 5

# simplified form = casefold, letters/digits only. Tiny on purpose: the real defence is length + the throttle.
_BLOCKLIST = frozenset({
    "passwordpassword", "password1234", "password12345", "password123456", "password1234567", "123456789012",
    "1234567890123", "12345678901234", "123456789012345", "qwertyuiopas", "qwertyuiop12", "qwertyuiop123",
    "asdfghjklzxc", "zxcvbnmasdfg", "iloveyou1234", "letmein12345", "welcome12345", "changeme1234",
    "administrator", "trustno1trustno1", "correcthorsebatterystaple", "abcdefghijkl", "abcdefghijklm",
    "abc123abc123", "1q2w3e4r5t6y", "1qaz2wsx3edc", "qazwsxedcrfv", "aitutoraitutor", "tutortutortutor",
})
# a weak word followed only by digits ("password20261212") is as weak as the word
_WEAK_ROOTS = frozenset({"password", "passwort", "haslo", "qwertyuiop", "iloveyou", "letmein", "welcome", "changeme",
                         "administrator", "admin", "aitutor", "tutor", "trustno"})


class PasswordError(ValueError):
    """The password was refused by the policy; str(e) is a complete, user-facing sentence (never contains the password)."""


def normalize(password: str) -> str:
    """NFKC (phone keyboards may produce compatibility / composed-vs-decomposed forms, e.g. full-width letters, the
    Polish ł/ą as one or two code points) and trim the whitespace a phone's auto-complete tends to append. The SAME
    function runs when the password is set and when it is checked."""
    return unicodedata.normalize("NFKC", password or "").strip()


def _simplify(s: str) -> str:
    return "".join(ch for ch in s.casefold() if ch.isalnum())


def check_policy(password: str, token: str | None = None) -> str:
    """Return the normalized password when acceptable, else raise PasswordError."""
    if len(password or "") > MAX_LEN * 4:       # refuse before doing any Unicode work on something silly
        raise PasswordError(f"Too long: use at most {MAX_LEN} characters.")
    pw = normalize(password)
    if len(pw) < MIN_LEN:
        raise PasswordError(
            f"Too short: use at least {MIN_LEN} characters. Tip: a passphrase of 3-4 unrelated words is long, "
            "easy to type on a phone keyboard and hard to guess (avoid song lines, quotes and anything about you).")
    if len(pw) > MAX_LEN:
        raise PasswordError(f"Too long: use at most {MAX_LEN} characters.")
    if any(unicodedata.category(ch).startswith("C") for ch in pw):
        raise PasswordError("The password contains control or invisible characters; use ordinary characters.")
    # before the strength checks: a token is high-entropy but looks "repetitive" to them, and the message must be clear
    if token and hmac.compare_digest(pw.encode(), normalize(token).encode()):
        raise PasswordError("The password must not be the access token; the token is the separate fallback.")
    if len(set(pw)) < MIN_DISTINCT:
        raise PasswordError(f"Too repetitive: use at least {MIN_DISTINCT} different characters.")
    codes = [ord(c) for c in pw]
    longest = max(_steps_in_a_row(codes, 1), _steps_in_a_row(codes, -1))
    # "123456789012" is ascending apart from the wrap, so a single break must not make it look random
    if longest >= max(6, int(len(pw) * 0.7)):
        raise PasswordError("That is mostly a simple sequence of characters; choose something less predictable.")
    simple = _simplify(pw)
    if simple in _BLOCKLIST or simple.rstrip("0123456789") in _WEAK_ROOTS:
        raise PasswordError("That password is far too common; choose a passphrase of 3-4 unrelated words.")
    return pw


def _steps_in_a_row(codes: list[int], step: int) -> int:
    """Longest run of consecutive code points that each differ by `step` (how sequence-like the password is)."""
    best = run = 0
    for a, b in zip(codes, codes[1:]):
        run = run + 1 if b - a == step else 0
        best = max(best, run)
    return best


# ---- hash / verify ---------------------------------------------------------------------------------------

def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def _scrypt(pw: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    # maxmem: scrypt needs 128*n*r (+ small); the stdlib default limit is 32 MiB, i.e. exactly our n=2**15
    return hashlib.scrypt(pw.encode("utf-8"), salt=salt, n=n, r=r, p=p, dklen=DKLEN,
                          maxmem=128 * n * r * p + 4 * 1024 * 1024)


@dataclass(frozen=True)
class Record:
    n: int
    r: int
    p: int
    salt: bytes
    digest: bytes

    def describe(self) -> str:
        return f"scrypt N={self.n} r={self.r} p={self.p} ({128 * self.n * self.r // 2 ** 20} MiB), {len(self.salt)}-byte salt"

    def line(self) -> str:
        return f"scrypt$v=1$n={self.n},r={self.r},p={self.p}${_b64(self.salt)}${_b64(self.digest)}"


def hash_password(password: str, n: int = SCRYPT_N, r: int = SCRYPT_R, p: int = SCRYPT_P) -> Record:
    """Hash an ALREADY policy-checked password with a fresh random salt."""
    salt = secrets.token_bytes(SALT_LEN)
    return Record(n, r, p, salt, _scrypt(normalize(password), salt, n, r, p))


def parse_record(line: str) -> Record:
    """Strict parser; ValueError on anything unexpected (wrong scheme, out-of-range parameters, bad lengths)."""
    parts = line.strip().split("$")
    if len(parts) != 5 or parts[0] != "scrypt" or parts[1] != "v=1":
        raise ValueError("unknown password file format")
    try:
        params = dict(kv.split("=", 1) for kv in parts[2].split(","))
        n, r, p = int(params["n"]), int(params["r"]), int(params["p"])
        salt, digest = _unb64(parts[3]), _unb64(parts[4])
    except (KeyError, ValueError) as e:
        raise ValueError("malformed password file") from e
    if not (2 ** 10 <= n <= MAX_N and n & (n - 1) == 0 and 1 <= r <= MAX_R and 1 <= p <= MAX_P):
        raise ValueError("password file has out-of-range scrypt parameters")
    if len(salt) < 8 or len(digest) != DKLEN:
        raise ValueError("password file has a bad salt or hash length")
    return Record(n, r, p, salt, digest)


def verify(record: Record, candidate: str) -> bool:
    """Constant-time check of an attempt. ALWAYS runs the full KDF (also for an over-long or empty attempt: those are
    truncated/normalized first), so the time does not depend on how close the attempt was."""
    pw = normalize(candidate)[: MAX_LEN + 1]        # > MAX_LEN can never match; truncating bounds the work
    derived = _scrypt(pw, record.salt, record.n, record.r, record.p)
    return hmac.compare_digest(derived, record.digest)


# ---- state files -----------------------------------------------------------------------------------------

def _write_private(path: Path, data: str) -> None:
    from .agent import write_private      # atomic (tmp + rename), 0600
    write_private(path, data)


def read_record(path: Path) -> Record | None:
    """None when there is no file; ValueError when the file exists but is unusable."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError) as e:
        raise ValueError(f"cannot read the password file: {type(e).__name__}") from e
    return parse_record(text)


def read_epoch(path: Path | None) -> str:
    try:
        v = path.read_text(encoding="utf-8").strip() if path else ""
    except (OSError, UnicodeDecodeError):
        return ""
    return v if 16 <= len(v) <= 128 and v.isalnum() else ""


def bump_epoch(path: Path) -> str:
    epoch = secrets.token_hex(16)
    _write_private(path, epoch + "\n")
    return epoch


def set_password(state_dir: Path, password: str, token: str | None = None) -> Record:
    """Policy-check, hash and store. The epoch is bumped FIRST: every browser is signed out before the new verifier exists."""
    pw = check_policy(password, token)
    rec = hash_password(pw)
    bump_epoch(state_dir / EPOCH_FILE)
    _write_private(state_dir / PASSWORD_FILE, rec.line() + "\n")
    return rec


def clear_password(state_dir: Path) -> bool:
    """Remove the verifier (and sign every browser out). False when there was none."""
    path = state_dir / PASSWORD_FILE
    if not path.exists():
        return False
    bump_epoch(state_dir / EPOCH_FILE)
    path.unlink(missing_ok=True)
    return True


def file_mode_warning(path: Path) -> str | None:
    try:
        mode = path.stat().st_mode & 0o777
    except OSError:
        return None
    if mode & 0o077:
        return f"{path} has permissions {mode:04o}; it should be 0600 (chmod 600 {path})"
    return None


# ---- brute-force throttle --------------------------------------------------------------------------------

BUCKET_FREE_FAILS = 5           # per client hint: the 5th consecutive failure starts the first lockout
GLOBAL_FREE_FAILS = 15          # over all hints (hints are spoofable): the real ceiling
LOCK_BASE_S = 30                # first lockout; doubles with every further consecutive failure ...
LOCK_CAP_S = 900                # ... up to 15 minutes
FORGET_AFTER_S = 3600           # a bucket with no attempt for this long starts from zero
MAX_BUCKETS = 256


class _Slot:
    __slots__ = ("fails", "locked_until", "last")

    def __init__(self) -> None:
        self.fails = 0
        self.locked_until = 0.0
        self.last = 0.0


class AttemptThrottle:
    """Exponential backoff for password attempts, per client hint AND globally.

    * begin() is called BEFORE the KDF and charges the attempt up front (so N parallel requests cannot all slip
      through before the first failure is recorded); success() refunds it. Requests that arrive while locked are
      refused without being charged and without any KDF work, so spamming a locked bucket costs the attacker
      nothing extra and the server nothing at all.
    * k-th consecutive failure at or beyond the free budget locks for min(LOCK_CAP_S, LOCK_BASE_S * 2**(k - free)).
      Defaults: bucket 5 failures -> 30 s, 60 s, 120 s ... 15 min; global 15 failures -> same ladder.
    * the global slot is a ceiling against hint rotation: at its cap an attacker gets ~4 guesses an hour in total.
      The price is that an attacker can keep PASSWORD sign-in locked for the owner; the token still works then.
    * the hint is NOT authentication (a client may send anything); it only separates well-behaved clients.
    """

    def __init__(self, clock=time.monotonic, bucket_free: int = BUCKET_FREE_FAILS, global_free: int = GLOBAL_FREE_FAILS,
                 base: float = LOCK_BASE_S, cap: float = LOCK_CAP_S, forget_after: float = FORGET_AFTER_S,
                 max_buckets: int = MAX_BUCKETS):
        self.clock = clock
        self.bucket_free, self.global_free = bucket_free, global_free
        self.base, self.cap, self.forget_after, self.max_buckets = base, cap, forget_after, max_buckets
        self._lock = threading.Lock()
        self._global = _Slot()
        self._buckets: dict[str, _Slot] = {}

    def _prune(self, now: float) -> None:
        for k in [k for k, s in self._buckets.items() if s.locked_until <= now and now - s.last > self.forget_after]:
            del self._buckets[k]
        g = self._global
        if g.locked_until <= now and now - g.last > self.forget_after:
            g.fails = 0

    def _charge(self, slot: _Slot, free: int, now: float) -> None:
        slot.fails += 1
        slot.last = now
        if slot.fails >= free:
            slot.locked_until = now + min(self.cap, self.base * 2 ** min(slot.fails - free, 30))

    def begin(self, hint: str = "") -> float:
        """0.0 = go ahead (the attempt is charged); > 0 = locked, retry in that many seconds (nothing charged)."""
        now = self.clock()
        with self._lock:
            self._prune(now)
            bucket = self._buckets.get(hint)
            if bucket is None:
                if len(self._buckets) >= self.max_buckets:      # hint spraying: share one bucket, never grow
                    hint = ""
                bucket = self._buckets.setdefault(hint, _Slot())
            wait = max(bucket.locked_until - now, self._global.locked_until - now, 0.0)
            if wait > 0:
                return wait
            self._charge(bucket, self.bucket_free, now)
            self._charge(self._global, self.global_free, now)
            return 0.0

    def success(self, hint: str = "") -> None:
        with self._lock:
            slot = self._buckets.get(hint) or self._buckets.get("")
            if slot is not None:
                slot.fails, slot.locked_until = 0, 0.0
            self._global.fails, self._global.locked_until = 0, 0.0

    def failures(self, hint: str = "") -> int:
        with self._lock:
            slot = self._buckets.get(hint)
            return slot.fails if slot else 0


def retry_after(wait: float) -> str:
    return str(max(1, math.ceil(wait)))


def hint_tag(hint: str) -> str:
    """Short pseudonymous id for log lines (the hint itself - a tailnet login or an IP - is never logged)."""
    return hashlib.sha256(("ai-tutor-hint|" + hint).encode()).hexdigest()[:6]
