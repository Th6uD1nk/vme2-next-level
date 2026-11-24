import re
from functools import lru_cache

from vmeg.scanner import tokens, walk

EMULATE_ID = re.compile(r'"[A-Za-z0-9_-]+"')

ACTIONS = ("build", "config", "exec", "async", "clear")

KERNEL_MODES = ("direct", "memory", "extended", "pipeline")


def read_kernel_list(items, last, line):
  while True:
    if last + 1 >= len(items) or items[last + 1][0] != "ident" or items[last + 1][1] in ACTIONS:
      raise ValueError(f"line {line}: expected a kernel name")
    last += 1
    if last + 1 >= len(items) or items[last + 1][0] != "ident" or items[last + 1][1] not in ACTIONS:
      raise ValueError(f"line {line}: expected build, config, exec, async or clear after the kernel name")
    actions = []
    while last + 1 < len(items) and items[last + 1][0] == "ident" and items[last + 1][1] in ACTIONS:
      last += 1
      actions.append(items[last][1])
      if last + 2 < len(items) and items[last + 1][1] == "|" and items[last + 2][1] in ACTIONS:
        last += 1
        continue
      break
    if last + 1 < len(items) and items[last + 1][1] == "|":
      raise ValueError(f"line {line}: expected an action after |")
    if "async" in actions and "exec" in actions:
      raise ValueError(f"line {line}: exec and async are two different executions, they cannot be combined")
    if last + 2 < len(items) and items[last + 1][0] == "punct" and items[last + 1][1] == "," and items[last + 2][0] == "ident":
      last += 1
      continue
    if last + 1 < len(items) and items[last + 1][0] == "ident" and items[last + 1][1] in ACTIONS:
      raise ValueError(f"line {line}: the actions of a kernel are separated by |")
    return last


def read_decorator(text, items, index):
  start = items[index][2]
  line = text.count("\n", 0, start) + 1
  if index + 2 >= len(items) or items[index + 1][1] not in ("kernel", "context") or items[index + 2][0] != "ident":
    raise ValueError(f"line {line}: expected '@kernel name'")
  last = read_kernel_list(items, index + 1, line)
  name_end = items[last][3]
  parens = 0
  seen = False
  words = 0
  for kind, value, _, _, _, _ in items[last + 1:]:
    if kind == "ident" and not seen:
      words += 1
    if kind == "punct" and value == "(":
      parens += 1
      if not seen and words < 2:
        raise ValueError(f"line {line}: @kernel needs a kernel name, then a function definition with its return type")
      seen = True
    elif kind == "punct" and value == ")":
      parens -= 1
    elif kind == "punct" and value in (";", "=") and parens == 0:
      break
    elif kind == "punct" and value == "{" and parens == 0:
      if seen:
        return ("decorator", start, name_end, name_end)
      break
  raise ValueError(f"line {line}: @kernel must be followed by a function definition")


def declared_name_at(items, index):
  at = index + 1
  if items[index][1] == "Transfer" and at < len(items) and items[at][1] == "(":
    while at < len(items) and items[at][1] != ")":
      at += 1
    at += 1
  return at if at < len(items) else None


def read_block_statements(text, items, open_index, close):
  statements = []
  contexts = {items[open_index][4] + 1: True}
  j = open_index + 1
  while j < len(items) and items[j][2] < close:
    kind, value, start, end, depth, prev = items[j]
    if kind == "punct" and value == "{":
      contexts[depth + 1] = contexts.get(depth, False) if prev in (";", "}", "{") else False
      j += 1
      continue
    if prev not in (";", "}", "{"):
      j += 1
      continue
    stop = None
    name_at = declared_name_at(items, j) if kind == "ident" and value in ("Transfer", "Int") else None
    if name_at is not None and contexts.get(depth) and name_at + 1 < len(items) and items[name_at][0] == "ident" and items[name_at + 1][1] == "=":
      k = j
      while items[k][1] != ";" or items[k][4] != depth:
        k += 1
      stop = k
    elif kind == "punct" and value == "." and j + 1 < len(items) and items[j + 1][1] == "async":
      line = text.count("\n", 0, start) + 1
      if not contexts.get(depth):
        raise ValueError(f"line {line}: .async must be at the top level of the @kernel block")
      if j + 2 >= len(items) or items[j + 2][1] != "{":
        raise ValueError(f"line {line}: expected '{{' after .async")
      k = j + 2
      end_pos = block_end(text, items, j + 2, start, ".async")
      while items[k][3] < end_pos:
        k += 1
      statements.append(("async-block", start, items[j + 2][2], items[k][3]))
      j = k + 1
      continue
    elif kind == "punct" and value == "." and j + 2 < len(items) and items[j + 1][1] in ("load", "store") and items[j + 2][1] == "{":
      k = j + 2
      while items[k][3] < block_end(text, items, j + 2, start, f".{items[j + 1][1]}"):
        k += 1
      stop = k
    elif kind == "punct" and value == "." and j + 2 < len(items) and items[j + 1][1] == "params" and items[j + 2][1] == ";":
      stop = j + 2
    elif kind == "punct" and value == "." and j + 2 < len(items) and items[j + 1][1] == "params" and items[j + 2][1] in ("{", "="):
      k = j + 2 if items[j + 2][1] == "{" else j + 3
      if items[k][1] != "{":
        raise ValueError(f"line {text.count(chr(10), 0, start) + 1}: expected '{{' after .params =")
      end_pos = block_end(text, items, k, start, ".params")
      while items[k][3] < end_pos:
        k += 1
      if items[j + 2][1] == "=":
        if k + 1 >= len(items) or items[k + 1][1] != ";":
          raise ValueError(f"line {text.count(chr(10), 0, start) + 1}: expected ';' after .params = {{ ... }}")
        k += 1
      stop = k
    elif kind == "punct" and value == "." and j + 2 < len(items) and items[j + 1][1] == "memory" and items[j + 2][1] == "=":
      k = j + 3
      while k < len(items) and (items[k][1] != ";" or items[k][4] != depth):
        k += 1
      if k >= len(items):
        raise ValueError(f"line {text.count(chr(10), 0, start) + 1}: expected ';' after .memory = ...")
      stop = k
    elif kind == "ident" and value == "for" and contexts.get(depth) and j + 3 < len(items) and items[j + 1][0] == "ident" and items[j + 2][1] == "in":
      k = j + 3
      while items[k][1] != "{":
        k += 1
      end_pos = block_end(text, items, k, start, "for")
      while items[k][3] < end_pos:
        k += 1
      stop = k
    if stop is None:
      j += 1
      continue
    statements.append(("block-statement", start, start, items[stop][3]))
    j = stop + 1
  return statements


def read_kernel_block(text, items, index):
  start = items[index][2]
  line = text.count("\n", 0, start) + 1
  last = read_kernel_list(items, index + 1, line)
  if last + 1 >= len(items) or items[last + 1][0] != "punct" or items[last + 1][1] != "{":
    raise ValueError(f"line {line}: @kernel inside a function must be followed by the kernel names and a block {{ ... }}")
  close = block_end(text, items, last + 1, start, "@kernel block") - 1
  inner = read_block_statements(text, items, last + 1, close)
  return [("kernel-block", start, items[last][3], items[last][3])] + inner + [("kernel-block-end", close, close, close)]


def read_emulate(text, items, index):
  start = items[index][2]
  line = text.count("\n", 0, start) + 1
  if index + 2 >= len(items) or items[index + 2][0] != "str" or not EMULATE_ID.fullmatch(items[index + 2][1]):
    raise ValueError(f"line {line}: expected @emulate \"id\", the id is made of letters, digits, - and _ between double quotes")
  if index + 5 >= len(items) or items[index + 3][1] != "." or items[index + 4][1] != "kernel" or items[index + 5][0] != "ident":
    raise ValueError(f"line {line}: @emulate \"id\" must be followed by '.kernel name'")
  end = items[index + 2][3]
  return ("emulate", start, end, end), items[index + 2][1][1:-1], line, items[index + 3][2]


def read_declare(text, items, index):
  start = items[index][2]
  line = text.count("\n", 0, start) + 1
  if index + 2 >= len(items) or items[index + 2][0] != "punct" or items[index + 2][1] != "{":
    raise ValueError(f"line {line}: @declare is followed by a block {{ ... }}")
  return ("declare", start, items[index + 2][2], block_end(text, items, index + 2, start, "@declare block"))


@lru_cache(maxsize=4)
def declare_scopes(text):
  items = list(walk(text))
  found = []
  for i, item in enumerate(items):
    if item[1] != "@" or i + 2 >= len(items) or items[i + 1][1] != "declare" or items[i + 2][1] != "{" or item[5] not in (";", "}", "{"):
      continue
    end = block_end(text, items, i + 2, item[2], "@declare block")
    limit = next((items[j][2] for j in range(i + 2, len(items)) if items[j][1] == "}" and items[j][4] == item[4]), len(text))
    found.append((item[2], items[i + 2][2], end, limit))
  return tuple(found)


def declare_is_global(text, block):
  return any(start == block[1] and limit == len(text) for start, _, _, limit in declare_scopes(text))


def visible_declares(text, position):
  return [("declare", start, opening, end) for start, opening, end, limit in declare_scopes(text) if end <= position < limit]


def read_emulate_block(text, items, index, ids):
  start = items[index][2]
  line = text.count("\n", 0, start) + 1
  if index + 2 >= len(items) or items[index + 2][0] != "str" or not EMULATE_ID.fullmatch(items[index + 2][1]):
    raise ValueError(f"line {line}: expected @emulate \"id\", the id is made of letters, digits, - and _ between double quotes")
  if index + 3 >= len(items) or items[index + 3][0] != "punct" or items[index + 3][1] != "{":
    raise ValueError(f"line {line}: inside a function @emulate \"id\" is followed by a block {{ ... }}")
  name = items[index + 2][1][1:-1]
  if name in ids:
    raise ValueError(f"line {line}: the id \"{name}\" of @emulate is already used at line {ids[name]}")
  ids[name] = line
  close = block_end(text, items, index + 3, start, "@emulate block") - 1
  if not any(items[j][1] == "@" and items[j + 1][1] == "kernel" for j in range(index + 4, len(items) - 1) if items[j][2] < close):
    raise ValueError(f"line {line}: the @emulate \"{name}\" block calls no kernel, write at least one @kernel call in it")
  return [("emulate-block", start, items[index + 3][3], items[index + 3][3]), ("emulate-block-end", close, close, close + 1)]


def check_emulate(blocks, ids, kernels):
  for k, block in enumerate(blocks):
    if block[0] != "emulate":
      continue
    following = blocks[k + 1] if k + 1 < len(blocks) else None
    if following is None or following[0] != "kernel" or following[1] != kernels[block[1]][1]:
      raise ValueError(f"line {kernels[block[1]][0]}: @emulate must be followed by a kernel definition with its body")


def kernel_opening(items, i):
  j = i + 2
  if j >= len(items) or items[j][0] != "ident":
    return None
  j += 1
  while j < len(items) and items[j][0] == "ident":
    j += 1
  if j < len(items) and items[j][0] == "punct" and items[j][1] == "{":
    return j
  return None


@lru_cache(maxsize=8)
def scanned_blocks(text):
  items = list(walk(text))
  blocks = []
  skip = 0
  nested = False
  ids = {}
  kernels = {}
  allowed = set()
  for i, (kind, value, start, end, depth, prev) in enumerate(items):
    if start < skip:
      continue
    if kind == "punct" and value == "@" and depth > 0:
      if prev in (";", "}", "{") and i + 1 < len(items) and items[i + 1][1] == "kernel":
        blocks.extend(read_kernel_block(text, items, i))
        nested = True
        continue
      if prev in (";", "}", "{") and i + 1 < len(items) and items[i + 1][1] == "declare":
        blocks.append(read_declare(text, items, i))
        skip = blocks[-1][3]
        nested = True
        continue
      if prev in (";", "}", "{") and i + 1 < len(items) and items[i + 1][1] == "emulate":
        blocks.extend(read_emulate_block(text, items, i, ids))
        nested = True
        continue
      line = text.count("\n", 0, start) + 1
      raise ValueError(f"line {line}: inside a function only '@kernel name {{ ... }}' is accepted")
    if kind == "punct" and value == "@" and depth == 0 and prev in (";", "}"):
      if i + 1 < len(items) and items[i + 1][1] == "declare":
        blocks.append(read_declare(text, items, i))
        skip = blocks[-1][3]
        continue
      if i + 1 < len(items) and items[i + 1][1] == "emulate":
        block, name, line, kernel_start = read_emulate(text, items, i)
        if name in ids:
          raise ValueError(f"line {line}: the id \"{name}\" of @emulate is already used at line {ids[name]}")
        ids[name] = line
        kernels[start] = (line, kernel_start)
        allowed.add(i + 3)
        blocks.append(block)
        continue
      blocks.append(read_decorator(text, items, i))
      continue
    if not (kind == "punct" and value == "." and i + 1 < len(items) and items[i + 1][1] in ("kernel", "context")):
      continue
    opening = kernel_opening(items, i)
    if depth != 0:
      if opening is not None and prev in (";", "}", "{"):
        line = text.count("\n", 0, start) + 1
        raise ValueError(f"line {line}: a kernel is written at the top level of a file, not inside a function")
      continue
    if prev not in (";", "}") and i not in allowed:
      continue
    if opening is not None:
      blocks.append(("kernel", start, items[opening][2], block_end(text, items, opening, start)))
      skip = blocks[-1][3]
  if nested:
    blocks.sort(key=lambda block: block[1])
  check_emulate(blocks, ids, kernels)
  return tuple(blocks)


def find_blocks(text):
  return list(scanned_blocks(text))

def block_end(text, items, open_index, start, name="block"):
  level = 0
  for kind, value, _, end, _, _ in items[open_index:]:
    if kind != "punct":
      continue
    if value == "{":
      level += 1
    elif value == "}":
      level -= 1
      if level == 0:
        return end
  line = text.count("\n", 0, start) + 1
  raise ValueError(f"line {line}: unterminated {name}")


def body_tokens(text, block):
  _, _, open_pos, end = block
  offset = open_pos + 1
  body = text[offset:end - 1]
  return [(k, v, s + offset, e + offset) for k, v, s, e in tokens(body)], end - 1


def kernel_name(text, block):
  return header_words(text, block)[1]


def header_words(text, block):
  words = [value for _, value, _, _ in tokens(text[block[1]:block[2]])]
  return words[1:] if words[0] == "." else words


def kernel_mode(text, block):
  return next((word for word in header_words(text, block)[2:] if word in KERNEL_MODES), None)


def decorator_calls(text, block):
  words = [value for _, value, _, _ in tokens(text[block[1]:block[3]])]
  calls = []
  i = 2
  while i < len(words):
    name = words[i]
    actions = []
    i += 1
    while i < len(words) and words[i] in ACTIONS:
      actions.append(words[i])
      i += 1
      if i + 1 < len(words) and words[i] == "|" and words[i + 1] in ACTIONS:
        i += 1
        continue
      break
    calls.append((name, tuple(actions)))
    i += 1
  return calls


def decorator_names(text, block):
  return [name for name, _ in decorator_calls(text, block)]
