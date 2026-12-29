from functools import lru_cache
import re

from vmee.memory import BUFFER_WORDS
from vmeg.blocks import decorator_calls, decorator_names, find_blocks, kernel_mode, kernel_name
from vmeg.host import declared_buffer_names, enclosing_function_tokens, file_buffer_names, function_buffer_names, visible_buffer_names
from vmeg.kernel import block_statement_records, kernel_transfers
from vmeg.macros import evaluate, known_macros, macro_events
from vmeg.parser import kernel_statements
from vmeg.scanner import tokens

NAME = re.compile(r"(?<!\w)[A-Za-z_]\w*")


def defines(text):
  return [(event["name"] + (event["params"] or ""), event["body"]) for event in macro_events(text) if event["kind"] == "define"]


@lru_cache(maxsize=8)
def global_buffer_names(text):
  return frozenset(file_buffer_names(list(tokens(text))))


@lru_cache(maxsize=8)
def decorators_by_kernel(text):
  found = {}
  for block in find_blocks(text):
    if block[0] == "decorator":
      for name in decorator_names(text, block):
        found.setdefault(name, []).append(block)
  return found


def declared_names(text, blocks, kernel):
  local = set()
  for block in decorators_by_kernel(text).get(kernel, ()):
    local |= function_buffer_names(text, block)
  return {"global": global_buffer_names(text), "local": local}


def load_links(loads, scope):
  return [(*link[:4], load["line"], link[4]) for load in loads if load["scope"] == scope for link in load["links"]]


def kernel_pieces(text, blocks, name, id_, compat=None):
  kernel = next((block for block in blocks if block[0] == "kernel" and kernel_name(text, block) == name), None)
  if kernel is None:
    raise ValueError(f"the kernel {name} of the @emulate \"{id_}\" is not defined in this file")
  mode = kernel_mode(text, kernel)
  loads, stores = kernel_transfers(kernel_statements(text, kernel, {}), known_macros(text, kernel[1]), name, mode == "extended", mode == "pipeline", compat=compat)
  return kernel, loads, stores


def body_texts(text, blocks, block):
  texts = []
  for other in blocks[blocks.index(block) + 1:]:
    if other[0] == "kernel-block-end":
      break
    statement = text[other[1]:other[3]]
    head = [value for _, value, _, _ in list(tokens(statement))[:2]]
    if head not in ([".", "params"], [".", "memory"]):
      texts.append(statement)
  return texts


def mark_steps(mode):
  return ("build", "config", "exec") if mode == "memory" else ("config", "exec")


def emulation_entry(text, blocks, id_, steps, first, last, local, pairs=None, memories=None, sequences=None, after=None, bodies=None, compat=None):
  names = list(dict.fromkeys(name for name, _ in steps))
  pieces = {name: kernel_pieces(text, blocks, name, id_, compat=compat) for name in names}
  modes = {name: kernel_mode(text, pieces[name][0]) for name in names}
  written = [record for sequence in sequences or [] for record in sequence]
  loads = [load for name in names for load in pieces[name][1]] + [record for record in written if record["kind"] == "load"]
  stores = [store for name in names for store in pieces[name][2]] + [record for record in written if record["kind"] == "store"]
  return {
    "id": id_,
    "kernel": names[0],
    "kernels": names,
    "steps": [(name, actions or mark_steps(modes[name])) for name, actions in steps],
    "pairs": pairs or [[] for _ in steps],
    "memories": memories or [None for _ in steps],
    "after": after or [[] for _ in steps],
    "bodies": bodies or [[] for _ in steps],
    "modes": modes,
    "mode": modes[names[0]],
    "first": first,
    "last": last,
    "global": load_links(loads, "global"),
    "local": load_links(loads, "local"),
    "definitions": list(dict.fromkeys(record["definition"] for record in loads + stores if record["definition"])),
    "variables": sorted({variable for record in loads + stores for line in record["calls"] or [] for variable in re.findall(r"\bvmeVar\w+", line)}),
    "stores": {"global": load_links(stores, "global"), "local": load_links(stores, "local")},
    "declared": {"global": global_buffer_names(text), "local": local},
  }


@lru_cache(maxsize=16)
def emulation_ids(text):
  return [list(tokens(text[b[1]:b[2]]))[2][1][1:-1] for b in find_blocks(text) if b[0] in ("emulate", "emulate-block")]


@lru_cache(maxsize=16)
def emulations(text, wanted=None, compat=None):
  blocks = find_blocks(text)
  found = []
  for k, block in enumerate(blocks):
    if block[0] in ("emulate", "emulate-block"):
      id_ = list(tokens(text[block[1]:block[2]]))[2][1][1:-1]
      if wanted is not None and id_ != wanted:
        continue
    if block[0] == "emulate":
      kernel = blocks[k + 1]
      name = kernel_name(text, kernel)
      entry = emulation_entry(text, blocks, id_, [(name, ())], text.count("\n", 0, kernel[1]) + 1, text.count("\n", 0, kernel[3] - 1) + 1, declared_names(text, blocks, name)["local"], compat=compat)
      found.append(dict(entry, form="mark"))
    elif block[0] == "emulate-block":
      close = next(other for other in blocks[k + 1:] if other[0] == "emulate-block-end")
      records = block_statement_records(text, blocks)
      given, kept = records[2], records[3]
      inside = [other for other in blocks[k + 1:] if other[0] == "kernel-block" and other[1] < close[1]]
      steps = [call for other in inside for call in decorator_calls(text, other)]
      sequences = [records[1][other[1]] for other in inside]
      bodies = [body_texts(text, blocks, other) if i == len(decorator_calls(text, other)) - 1 else [] for other in inside for i in range(len(decorator_calls(text, other)))]
      after = [[call for record in sequence for call in record["calls"]] if i == len(decorator_calls(text, other)) - 1 else [] for other, sequence in zip(inside, sequences) for i in range(len(decorator_calls(text, other)))]
      pairs = [given[other[1]][i] if i < len(given[other[1]]) else [] for other in inside for i in range(len(decorator_calls(text, other)))]
      memories = [kept[other[1]][i] if i < len(kept[other[1]]) and kept[other[1]][i] != "auto" else None for other in inside for i in range(len(decorator_calls(text, other)))]
      function = enclosing_function_tokens(text, block[1])
      local = set().union(*(visible_buffer_names(function, other[1]) for other in inside))
      entry = emulation_entry(text, blocks, id_, steps, text.count("\n", 0, block[1]) + 1, text.count("\n", 0, close[3] - 1) + 1, local, pairs, memories, sequences, after, bodies, compat=compat)
      found.append(dict(entry, form="block", at=block[1]))
  return found


def number(text):
  return evaluate(text or "0", lambda name: None)


def words(count):
  return count if isinstance(count, int) else number(count)


def overlap_notes(emulation):
  notes = {}
  placed = []
  for qualifier in ("global", "local"):
    for index, (buffer, count, offset, _, _, extended) in enumerate(emulation[qualifier]):
      start = number(offset)
      size = words(count)
      if start is None or size is None or extended:
        continue
      end = start + size - 1
      hits = [(other, written, max(start, first), min(end, last)) for other, written, first, last in placed if other == buffer and max(start, first) <= min(end, last)]
      if hits:
        notes.setdefault((qualifier, index), []).append(", ".join(f"overlaps {other} at {written or 0} (words {low}-{high})" for other, written, low, high in hits))
      placed.append((buffer, offset, start, end))
  return notes


def link_notes(emulation, definitions, overlaps=True):
  notes = overlap_notes(emulation) if overlaps else {}
  known = {name.split("(")[0] for name, _ in definitions}
  for qualifier in ("global", "local"):
    for index, (_, count, offset, source, _, extended) in enumerate(emulation[qualifier]):
      if source not in emulation["declared"][qualifier]:
        notes.setdefault((qualifier, index), []).append(f"'{source}' is not declared with Buffer")
      start = number(offset)
      size = words(count)
      if start is not None and size is not None and not extended and start + size > BUFFER_WORDS:
        notes.setdefault((qualifier, index), []).append(f"goes past the end of the buffer ({hex(BUFFER_WORDS)} words)")
      for name in dict.fromkeys(NAME.findall(offset)):
        if name not in known:
          notes.setdefault((qualifier, index), []).append(f"'{name}' has no #define in this file")
  return notes


def marked(line, notes, key):
  return f"{line}  <-- {'; '.join(notes[key])}" if key in notes else line


def buffer_lines(entries, notes, qualifier, way="from"):
  lines = []
  for index, (target, count, offset, source, _, extended) in enumerate(entries):
    place = f"at {offset}  " if offset else ""
    line = f"    {target:<8}{count} words{' extended' if extended else ''}  {place}{way} {source}"
    lines.append(marked(line, notes, (qualifier, index)))
  return lines


def buffer_slots(limit):
  return [f"{kind}_{n}" for kind in ("TOP", "BASE") for n in range(limit)]


BUFFERS = buffer_slots(4)
EXTENDED_BUFFERS = buffer_slots(8)


def full_lines(emulation, notes, way="from", empty=True):
  lines = []
  extended = emulation.get("mode") == "extended" or "extended" in (emulation.get("modes") or {}).values()
  for buffer in (EXTENDED_BUFFERS if extended else BUFFERS):
    links = [(qualifier, index, entry) for qualifier in ("global", "local") for index, entry in enumerate(emulation[qualifier]) if entry[0] == buffer]
    if not links and empty:
      lines.append(f"  {buffer:<8}not linked")
    for qualifier, index, (_, count, offset, source, _, extended) in links:
      line = f"  {buffer:<8}{qualifier:<8}at {offset or 0}  {count} words{' extended' if extended else ''}  {way} {source}"
      lines.append(marked(line, notes, (qualifier, index)))
  return lines


def format_listing(found, definitions, full=False):
  lines = []
  for emulation in found:
    notes = link_notes(emulation, definitions)
    stored = dict(emulation["stores"], declared=emulation["declared"], mode=emulation.get("mode"), modes=emulation.get("modes"))
    store_notes = link_notes(stored, definitions, overlaps=False)
    has_stores = bool(stored["global"] or stored["local"])
    mode = f"{emulation['mode']}, " if emulation.get("mode") else ""
    if emulation.get("form") == "block":
      lines.append(f"emulate \"{emulation['id']}\": kernels {', '.join(emulation['kernels'])} (lines {emulation['first']}-{emulation['last']})")
      lines.append("  calls:")
      lines += [f"    {name}  {' | '.join(actions)}" for name, actions in emulation["steps"]]
    else:
      lines.append(f"emulate \"{emulation['id']}\": kernel {emulation['kernel']} ({mode}lines {emulation['first']}-{emulation['last']})")
    if full:
      lines += full_lines(emulation, notes)
      if has_stores:
        lines.append("  stores:")
        lines += full_lines(stored, store_notes, "to", False)
      continue
    for qualifier in ("global", "local"):
      entries = emulation[qualifier]
      lines.append(f"  {qualifier} loads:" if entries else f"  {qualifier} loads: none")
      lines += buffer_lines(entries, notes, qualifier)
    for qualifier in ("global", "local"):
      if stored[qualifier]:
        lines.append(f"  {qualifier} stores:")
        lines += buffer_lines(stored[qualifier], store_notes, qualifier, "to")
  lines += ["", "defines of the file:"]
  lines += [f"  {name}  {value}" if value else f"  {name}" for name, value in definitions]
  return "\n".join(lines) + "\n"
