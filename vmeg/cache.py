import hashlib
import json
import os
import tempfile

_TAG = None


def compiler_tag():
  global _TAG
  if _TAG is not None:
    return _TAG
  here = os.path.dirname(__file__)
  h = hashlib.blake2b(digest_size=12)
  for name in sorted(os.listdir(here)):
    if not name.endswith(".py"):
      continue
    st = os.stat(os.path.join(here, name))
    h.update(f"{name}:{st.st_size}:{st.st_mtime_ns};".encode())
  _TAG = h.hexdigest()
  return _TAG


def kernel_hash(name, source, compat, staged, tag=None):
  h = hashlib.blake2b(digest_size=16)
  h.update((tag or compiler_tag()).encode())
  h.update(b"\0")
  h.update(name.encode())
  h.update(b"\0")
  h.update((compat or "").encode())
  h.update(b"\0")
  h.update(b"1" if staged else b"0")
  h.update(b"\0")
  h.update(source.encode())
  return h.hexdigest()


def cache_path(output_path):
  return f"{output_path}.vmegcache.json"


def load_cache(path):
  if not path or not os.path.exists(path):
    return {}
  try:
    with open(path, "r", encoding="utf-8") as f:
      data = json.load(f)
    return data if isinstance(data, dict) else {}
  except Exception:
    return {}


def save_cache(path, data):
  if not path:
    return
  directory = os.path.dirname(os.path.abspath(path))
  os.makedirs(directory, exist_ok=True)
  fd, tmp = tempfile.mkstemp(dir=directory, prefix=".vmegcache-")
  try:
    with os.fdopen(fd, "w", encoding="utf-8") as f:
      json.dump(data, f, separators=(",", ":"))
    os.replace(tmp, path)
  except Exception:
    if os.path.exists(tmp):
      os.unlink(tmp)
