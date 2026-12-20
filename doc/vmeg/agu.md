[Index](../VMEG.md) · [The kernel](kernel.md) · [Processing elements](pe.md)

# AGU variables

## Contents

- [4.1 Declaring an Agu](#41-declaring-an-agu)
- [4.2 Parameters](#42-parameters)
  - [4.2.1 Common parameters](#421-common-parameters)
  - [4.2.2 inner0](#422-inner0)
  - [4.2.3 Read AGUs](#423-read-agus)
  - [4.2.4 Write AGUs](#424-write-agus)
  - [4.2.5 The mode 2](#425-the-mode-2)
- [4.3 Binding an AGU to a pe](#43-binding-an-agu-to-a-pe)
  - [4.3.1 Sharing an AGU](#431-sharing-an-agu)
- [4.4 Errors](#44-errors)

## 4.1 Declaring an Agu

```c
Agu name = { count: 15 };
Agu(4) other = { count: 15 };
```

**Rules:**

- An `Agu` is declared in a kernel, or in the block of a pe.
- The mode of an AGU is its type: `Agu` and `Agu(4)` are the mode 4, and `Agu(m)` accepts any mode `m` from `0` to `15` (`0x0` to `0xf`). See [4.2](#42-parameters) for mode 4, [4.2.5](#425-the-mode-2) for mode 2, and [4.2.6](#426-modes-0-to-15-and-extra-parameters) for the full range `0..15`.
- An AGU written directly in the braces of `.top`, `.base` or `.write` has no type: it is in the mode 4.
- The parameters are written in braces, each one with `:` between its name and its value ([2.2](language.md#22-variables)).
- A value is a number, an `Int`, an expression ([2.5](language.md#25-expressions)) or a name that `vmegc` does not know ([2.6](language.md#26-numbers-macros-and-unknown-names)).
- The values are the **real values of the registers**: nothing is added or removed. `count: 15` is 16 words.
- An `Agu` does nothing until a pe uses it: see [4.3](#43-binding-an-agu-to-a-pe).

## 4.2 Parameters

The parameters of the mode 4, the default mode.

| Parameter | Read AGU (`.top`, `.base`) | Write AGU (`.write`) | Meaning |
|---|---|---|---|
| `count` | required | required | the number of words, minus 1 |
| `offset` | yes | yes | where the AGU starts in the buffer |
| `step` | yes | yes | the distance between two words |
| `inner0` | yes | yes | an inner range ([4.2.2](#422-inner0)) |
| `inner1` | yes | yes | a second inner range (`{ count, step }`) |
| `reverse` | yes | yes | the order of the words is inverted |
| `reverseInner` | yes | yes | reverses the `inner0` range |
| `repeat` | yes | no | the inner range is repeated ([4.2.3](#423-read-agus)) |
| `bitrev` | yes | yes | FFT bit-reversal order (`p = 0..7`) |
| `modulo` | yes | no | modulo wrap for `Agu(12)` |
| `cyc` | yes | yes | a delay in cycles ([4.2.3](#423-read-agus), [4.2.4](#424-write-agus)) |
| `bubbles` | no | yes | words of zero before the data ([4.2.4](#424-write-agus)) |
| `sync` | no | yes | the data can be read by an operation of the same run ([4.2.4](#424-write-agus)) |
| `decim` | no | yes | write only at the end of each `inner0` block |
| `lastOnly` | no | yes | write only the final word of `count` |

### 4.2.6 Modes 0 to 15 and extra parameters

All AGU modes `Agu(0)` through `Agu(15)` are available. Depending on the chosen mode, `count`, `inner0` and `inner1` are enabled independently.

- `Agu(6)` with both `reverse: true` and `reverseInner: true` steps `count` and `inner0` down independently.
- Avoid configurations known to stall or run slowly: `step: 0` in `Agu(2)`, an even `step` with an odd `count` in `Agu(4)`, and `Agu(12)` with `count: 1023` combined with `bitrev` or `modulo` edge values.

### 4.2.1 Common parameters

| Parameter | Value | Default |
|---|---|---|
| `count` | the number of words minus 1: `count: 15` is 16 words | required |
| `offset` | the position in the buffer, in words, where the AGU starts. A signed number from -32768 to 32767 | 0 |
| `step` | the distance between two successive words, in words | 1 |
| `reverse` | `true` inverts the order of the words: a read of 16 words gives 15, 14, …, 0, and a write puts the word 0 on the position 15, the word 1 on the 14, and so on | `false` |

```c
Agu t = { count: 15, offset: -16, step: 2, reverse: true };
```

### 4.2.2 inner0

`inner0` describes a range of words inside the AGU. It has its own parameters, `count` and `step`, written in braces.

```c
Agu t = { count: 15, inner0: { count: 15, step: 1 } };
```

| Parameter of `inner0` | Value |
|---|---|
| `count` | the number of words of the range, minus 1. Required |
| `step` | the distance between two words of the range, in words. Required. A `step` of 0 means no range |

- The parameters of `inner0` can not have parameters of their own.
- `inner1` is currently not supported.
- With `repeat` it is the range that is repeated, see [4.2.3](#423-read-agus).

### 4.2.3 Read AGUs

A read AGU is bound with `.top` or `.base`. It takes the common parameters and `repeat`.

`repeat: true` repeats the range of `inner0` for as long as the run lasts, whatever the `count` of the AGU.

```c
Agu cycled = { count: 15, inner0: { count: 3, step: 1 }, repeat: true };
```

**Explanation of the code above:**

- `inner0: { count: 3, step: 1 }` is a range of 4 words, one after the other.
- `repeat: true` reads this range again and again, for as long as the run lasts: the `count: 15` of the AGU does not stop it.

**Rules:**

- The `mat4x4-mul-batch` sample reads a matrix of 16 words this way, again and again while the vectors go by.
- A read AGU (`.top` or `.base`) also accepts `cyc` (0 to 255, expression, or `auto` / `auto ± shift`). It delays the start of the read stream by `cyc` cycles (`i = cycle - cyc`); before `cyc`, it holds the last word read by that AGU from the previous run (`0` on the first run), and after `count` it holds the last word of the stream. `cyc: auto` resolves to `3 * depth`, aligning the read stream with the upstream `Staging` operand at that operation.

### 4.2.4 Write AGUs

A write AGU is bound with `.write`. It writes the result of the pe into the buffer of the pe. It takes the common parameters and `cyc`, `bubbles` and `sync`.

```c
Agu w = { count: 15, cyc: 9, bubbles: 5, sync: true };
```

| Parameter | Value |
|---|---|
| `cyc` | the delay of the write, from 0 to 255 (currently not checked): a number, `auto`, or `auto` with a shift, see below. A result computed at the cycle `c` is written on the word `c + 6 - cyc + bubbles`: a larger `cyc` writes earlier |
| `bubbles` | from 0 to 4095. The written stream is shifted by `bubbles` words, and the first ones are zeros |
| `sync` | `true` makes the data readable by an operation of the same run |

- `sync` waits no cycle. For an operation to see the data, the write has to come at least 7 positions after the cycle that computed it, that is `6 - cyc + bubbles >= 7`. This is for you to set with `cyc` and `bubbles`: `vmegc` does not compute it.

`cyc` compensates the time that the operations of the pe need to produce the data. It is written as a number, as `auto`, or as `auto` with a shift:

```c
Agu a = { count: 15, cyc: 9 };
Agu b = { count: 15, cyc: auto };
Agu c = { count: 15, cyc: auto - 1 };
Agu d = { count: 15, cyc: auto + shift };
```

**Explanation of the code above:**

- `auto` lets vmeg work out the number, so that the stream is aligned on the first element that leaves the pe. An operation takes 3 cycles to write its result and the write to the buffer takes 3 more: one operation gives 6, two chained operations give 9. An operation that reads a Staging variable comes after the operation that set it, so the chain goes across the pes. `mac` and `acc` count like the other operations.
- A shift is written after `auto`: `auto - 1`, `auto + 1`, or `auto` plus or minus an `Int` or a macro. It uses the same expressions as the rest of the language, and it is the way to read an element other than the first one, for example the fourth element of each group of a `mac`.

**Rules:**

- `auto` is accepted in the `cyc` of read AGUs (`3 * depth`, aligned with the upstream `Staging` operand) and write AGUs (`3 + 3 * depth`). The pe (or buffer for `.top` / `.base`) that owns the AGU needs a matching operation or read; when an Agu variable is shared, it follows the first pe that binds it, and `vmegc` warns when another pe that shares it needs a different delay ([7.3](staging-routing.md#73-warnings)).

### 4.2.5 The mode 2

```c
Agu(2) twiddles = { offset: 128, count: 7, inner0: { count: 3, step: 1 }, repeat: true };
Agu(2) w = { offset: 4, count: 15, step: 2, cyc: 6, bubbles: 2, sync: true };
```

| Parameter | Read AGU | Write AGU | Value |
|---|---|---|---|
| `count` | required | required | the number of words minus 1, as in [4.2.1](#421-common-parameters) |
| `offset` | yes | yes | as in [4.2.1](#421-common-parameters) |
| `step` | yes | yes | the step of `count`, in words. Default 1. It only divides `count`, see below |
| `inner0` | yes | yes | the ring: `inner0: { count: 3, step: 1 }`, as in [4.2.2](#422-inner0) |
| `reverse` | yes | yes | as in [4.2.1](#421-common-parameters) |
| `repeat` | yes | no | the ring token: the ring is read again and again |
| `cyc` | yes | yes | as in [4.2.3](#423-read-agus) and [4.2.4](#424-write-agus) |
| `bubbles`, `sync` | no | yes | as in [4.2.4](#424-write-agus) |

**Explanation of the code above:**

- `twiddles` is the AGU of the twiddles of the `fft-dif-16-point-radix-2` sample. `count: 7` gives 8 reads and `inner0: { count: 3, step: 1 }` a ring of 4 words, starting at the word 128.
- `w` writes 16 words from the word 4, with the delay, the bubbles and the sync of a mode 4 write AGU. The write AGU of the mode 2 has not been measured on the PSP.

**What a read AGU gives in the mode 2** (measured on the PSP with the `samples/debug/vmegc-agu-2` sample, a table where the word `n` holds `n + 1` read through the AGU):

With `M = count / step + 1` and `R = inner0 count / inner0 step + 1`:

- with `inner0` and `repeat`: the AGU reads `lcm(M, R)` words, then holds the last one. The word read number `n` is the word `offset + (n mod R) * inner0 step`.
- with `inner0` and no `repeat`: the AGU reads `M` words one after the other from `offset` (measured with an `inner0` step of 1), then holds the last one. The `inner0` is not used.
- without `inner0`, with or without `repeat`: the AGU always reads the word `offset`.
- `step` only divides `count`: it does not change the addresses of a stream with a ring (measured with the steps 2, 3 and 4 and a ring of 4 words).

| `count` | `step` | `inner0` | `repeat` | Words read |
|---|---|---|---|---|
| 7 | 1 | `{ count: 3, step: 1 }` | yes | 1 2 3 4 1 2 3 4, then 4 held |
| 5 | 1 | `{ count: 3, step: 1 }` | yes | 1 2 3 4 three times (12 words), then 4 held |
| 3 | 1 | `{ count: 7, step: 1 }` | yes | 1 to 8, then 8 held |
| 0 | 1 | `{ count: 3, step: 1 }` | yes | 1 2 3 4, then 4 held |
| 7 | 1 | `{ count: 6, step: 2 }` | yes | 1 3 5 7 1 3 5 7, then 7 held |
| 14 | 2 | `{ count: 3, step: 1 }` | yes | 1 2 3 4 1 2 3 4, then 4 held |
| 7 | 1 | `{ count: 3, step: 1 }` | no | 1 to 8, then 8 held |
| 7 | 1 | none | no | 1 1 1 1 … |

**Rules:**

- The `count` and the `step` of a range are written so that `count` is a multiple of `step`: `count` of the AGU and `step`, `count` of `inner0` and its `step`. A `count` that is not a multiple of its step has been seen to stop the ME on the PSP.
- `vmegc` writes `step` and `count` in the register `COUNT` (`step` in the high 16 bits), and `inner0` in `INNER_0` with its `step` in the high 16 bits. The two fields of `INNER_0` are in the other order in the mode 4. `repeat` writes the ring token in `FORMAT_0`. An `Agu(2)` without `inner0` writes no `INNER_0`.
- A step of 0, `reverse`, and an `inner0` with a `step` other than 1 and no `repeat` have not been measured in the mode 2.
- An AGU written directly in the braces of a pe is in the mode 4: for the mode 2, declare an `Agu(2)` variable and bind it.

## 4.3 Binding an AGU to a pe

An AGU is bound to a pe in the block of the pe, with `.top`, `.base` or `.write`:

```c
Agu t = { count: 15 }, w = { count: 15 };

.pe0 { .top = t; .write = w; }
.pe1 { .top = { count: 15 }; }
```

**Rules:**

- `.top` and `.base` bind a read AGU, `.write` binds a write AGU. A pe has one AGU of each of the three.
- The AGU is an `Agu` variable (`.top = t;`), or its parameters written directly in braces (`.top = { count: 15 };`).
- The pe is written `pe0` to `pe3`, or `pe[p]` with a number or a loop variable.
- Each of the three can be set once in a pe.
- An `Agu` variable is bound to one kind only: the same variable cannot be given to `.top` and to `.base`.

### 4.3.1 Sharing an AGU

An `Agu` variable that several pes bind is **one** AGU. It belongs to the first pe that binds it, its parameters are written once, and the other pes read or write through it: they get the same addresses.

```c
Agu t = { count: 15 };
Agu w = { count: 15 };

for p in 0..3 {
  pe[p] { .top = t; .write = w; .spad = top0 + top0; }
}
```

**Rules:**

- Sharing is the way to give the same stream to several pes. With the parameters written directly in each pe, every pe has its own AGU.
- The owner pe is also the pe that `cyc: auto` looks at ([4.2.4](#424-write-agus)).

## 4.4 Errors

The parameters of an `Agu` variable are checked when a pe binds it, so the messages name the pe (`pe0.top`). The messages start with `line N:`, left out here.

| Section | Message | Cause |
|---|---|---|
| [4.1](#41-declaring-an-agu) | `the Agu variable 'a' is declared twice` | two `Agu` with the same name |
| [4.1](#41-declaring-an-agu) | `'a' is already declared as a Staging variable` | the name belongs to a Staging variable (or `a Transfer variable`) |
| [4.1](#41-declaring-an-agu) | `the Agu mode 3 is not described (2, 4)` | `Agu(n)` with a mode other than 2 and 4 |
| [4.1](#41-declaring-an-agu) | `pe0.top: the mode of an Agu is its type, write Agu(4) or Agu(2)` | `mode` written as a parameter |
| [4.2](#42-parameters) | `pe0.top: 'count' is required` | an AGU without `count` |
| [4.2](#42-parameters) | `pe0.top: unknown parameter 'foo' (count, offset, …)` | a name that is not a parameter of this kind of AGU, the message lists the ones that are |
| [4.2](#42-parameters) | `pe0.top: duplicate parameter 'count'` | the same parameter written twice |
| [4.2](#42-parameters) | `pe0.top: 'count' takes a value, not parameters between braces` | braces given to a parameter that takes a value |
| [4.2.1](#421-common-parameters) | `pe0.top: the offset 40000 is outside -32768 to 32767` | an `offset` that does not fit in 16 bits |
| [4.2.1](#421-common-parameters) | `pe0.top: reverse takes true or false` | `reverse` with another value (same for `repeat` and `sync`) |
| [4.2.2](#422-inner0) | `pe0.top: 'inner0' takes parameters between braces: inner0: { count: 15, step: 1 }` | `inner0` with a value |
| [4.2.2](#422-inner0) | `pe0.top.inner0: unknown parameter 'foo' (count, step)` | a parameter of `inner0` other than `count` and `step` |
| [4.2.2](#422-inner0) | `pe0.top.inner0: duplicate parameter 'count'` | the same parameter of `inner0` written twice |
| [4.2.2](#422-inner0) | `pe0.top.inner0: 'step' is required` | `inner0` without `count` or without `step` |
| [4.2.2](#422-inner0) | `braces cannot be nested more than one level inside the parameters` | braces inside the braces of `inner0` |
| [4.2.4](#424-write-agus) | `pe0.write: the bubbles 5000 are outside 0 to 4095` | `bubbles` out of range |
| [4.2.4](#424-write-agus) | `pe0.write: auto is only for cyc` | `auto` in a parameter other than `cyc` |
| [4.2.4](#424-write-agus) | `auto is reserved for the cyc of a write AGU` | an `Int` named `auto` |
| [4.2.3](#423-read-agus) | `pe0.top: cyc auto needs a read of top0` | `cyc: auto` on a read AGU whose buffer is not read |
| [4.2.4](#424-write-agus) | `pe0.write: cyc auto needs an operation in pe0` | `cyc: auto` on a pe without an operation that leaves it |
| [4.3](#43-binding-an-agu-to-a-pe) | `unknown Agu variable 'zzz'` | `.top = zzz;` with a name that is not an `Agu` |
| [4.3](#43-binding-an-agu-to-a-pe) | `pe0.top is already set at line N` | the same AGU kind set twice in a pe |
| [4.3](#43-binding-an-agu-to-a-pe) | `the Agu variable 'a' is already bound to .top, it cannot be bound to .base` | one variable given to two kinds |
| [4.3](#43-binding-an-agu-to-a-pe) | `pe6: processing element out of range (pe0 to pe3)` | a pe number above 3 |
