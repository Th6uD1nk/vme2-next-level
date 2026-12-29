import os
import re
import sys
import tempfile

from vmee.extract import chosen_emulation, host_program
from vmee.listing import emulation_ids
from vmee.host import build_program, run_program
from vmee.machine import Emulator
from vmee.trace import replay


def choose_source(sources, identifier, compat=None):
  having = [(path, text) for path, text in sources if identifier in emulation_ids(text)]
  if len(having) == 1:
    return having[0]
  if len(having) > 1:
    raise ValueError(f"the @emulate \"{identifier}\" is in {' and '.join(path for path, _ in having)}")
  if len(sources) == 1:
    chosen_emulation(sources[0][1], identifier, compat=compat)
  known = ", ".join(id_ for _, text in sources for id_ in emulation_ids(text))
  raise ValueError(f"no @emulate with the id '{identifier}' ({known if known else 'there is no @emulate in these files'})")


def variant_id(sources, identifier, index):
  ids = [id_ for _, text in sources for id_ in emulation_ids(text)]
  suffix = re.compile(re.escape(identifier) + r"((?:_\d+)+)")
  variants = [match.group(1)[1:].replace("_", ",") for match in (suffix.fullmatch(other) for other in ids) if match]
  if identifier in ids:
    if index is not None:
      raise ValueError(f"the @emulate \"{identifier}\" has no variants, --index does not go with it")
    return identifier
  if not variants:
    return identifier
  if index is None:
    raise ValueError(f"the @emulate \"{identifier}\" is a kernel with variants, give --index=n,m... ({'; '.join(variants)})")
  chosen = index.replace(" ", "")
  if chosen not in variants:
    raise ValueError(f"the @emulate \"{identifier}\" has no variant {chosen} ({'; '.join(variants)})")
  return identifier + "_" + chosen.replace(",", "_")


def unbound_pointers(trace):
  return [line.split()[2] for line in trace.splitlines() if line.split()[:2] == ["#", "unbound"]]


def array_table(trace):
  table = {}
  for line in trace.splitlines():
    parts = line.split()
    if parts[:2] == ["#", "array"]:
      table[parts[2]] = (int(parts[3], 16), int(parts[4]))
  return table


def arrays_text(emulator, table):
  lines = []
  for name, (address, count) in table.items():
    first = emulator.memory_address(address)
    words = [emulator.memory.get(first + 4 * index) for index in range(count)]
    if any(word is not None for word in words):
      lines.append(name + " " + " ".join("-" if word is None else "%x" % word for word in words))
  return "".join(line + "\n" for line in lines)


def run_emulation(text, identifier, trace_path=None, others=(), compat=None, uses=(), verbose=False):
  note = (lambda msg: print(f"vmeemu: {msg}", file=sys.stderr, flush=True)) if verbose else (lambda msg: None)
  steps = len(chosen_emulation(text, identifier, compat=compat)["steps"])
  emulator = Emulator()
  traces = []
  with tempfile.TemporaryDirectory() as folder:
    note(f"extracting {identifier}")
    program = host_program(text, identifier, others, compat, uses)
    note("building with g++")
    executable = build_program(program, folder)
    path = os.path.join(folder, "arrays.txt")
    arguments = ()
    note(f"running ({steps} step{'s' if steps != 1 else ''})")
    for step in range(steps):
      trace = run_program(executable, (str(step), *arguments))
      traces.append(trace)
      replay(emulator, trace)
      for name in unbound_pointers(trace):
        emulator.warn(f"the pointer {name} is not bound to an array, it reads zeros: give it one with --use {name}=array")
      with open(path, "w", encoding="utf-8") as f:
        f.write(arrays_text(emulator, array_table(trace)))
      arguments = (path,)
  if trace_path is not None:
    with open(trace_path, "w", encoding="utf-8") as f:
      f.write("".join(traces))
  return emulator
