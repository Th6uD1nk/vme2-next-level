# vmee

**vmee** is the first emulator designed for the execution and the debugging of VME kernels, through the vmeg language. It plays a kernel written in a `.vmeg.c` or `.vmeg.cpp` file on a model of the VME, and shows the content of the buffers, without a PSP.

**vmeh** writes the program that runs the same kernels on the PSP. It writes the content of the buffers in the same format as vmee, so that the two results can be compared.

**vmegt** builds and runs the `@emulate` kernels of a file on the PSP through psplink, one after the other, and writes their logs in one file.

A quick example, a kernel marked for the emulator, and the command that plays it:

```c
// main.vmeg.cpp
@emulate "add-test"
.kernel add direct {
  Agu t = { count: 15 }, w = { count: 15, cyc: auto };
  .pe0 { .top = t; .write = w; .spad = top0 + top0; }
}

@kernel add config | exec
void run(void) {
}
```

```
vmee --run add-test main.vmeg.cpp
```

## Contents

| | Page | What it covers |
|---|---|---|
| 1 | [Running vmee](#1-running-vmee) | `--run`, several files, the window of the buffers, `--trace`, `--compat`, `--use` |
| 2 | [Traces](#2-traces) | the trace file, the lines `W` and `M` |
| 3 | [Running on the PSP with vmeh](#3-running-on-the-psp-with-vmeh) | the build, the kernels, `config.txt`, `log.txt`, `vmegt`, the comparison with vmee |
| 4 | [Supported features](#4-supported-features) | what `vmee` emulates from a user perspective |

## 1. Running vmee

Details: [Running vmee](vmee/running.md)

## 2. Traces

Details: [Traces](vmee/traces.md)

## 3. Running on the PSP with vmeh

Details: [Running on the PSP with vmeh](vmee/vmeh.md) · [Running on the PSP with vmegt](vmee/vmegt.md)

## 4. Supported features

| Area | Emulated features |
|---|---|
| Kernels | `direct`, `memory`, `extended`, `pipeline` (including `.mode = full;`) |
| Transfers | `Transfer`, `Transfer(Words)`, `Transfer(Halves)`, `Transfer(Bytes)` |
| AGUs | `Agu(0)` to `Agu(15)` with `inner0`, `inner1`, `reverse`, `reverseInner`, `repeat`, `bitrev`, `modulo`, `decim`, `lastOnly`, `cyc`, `bubbles`, `sync` |
| Output modifiers | `.post` and raw `modA`, `modB`, `modC` (bypass, pair/global butterfly, shift, signed/unsigned clamp, bias, hold, delay) |
| Interconnect | `xpcr` (read unpack `0..7` and write pack) and `skew` (stream broadcast with `1..4` cycle delay) |

Known stalling AGU configurations (for example `step: 0` in `Agu(2)` or an even `step` with an odd `count` in `Agu(4)`) are flagged by `vmee`.
