## VME VADPCM 24-Voice Audio Streaming

This sample decodes and mixes up to 24 VADPCM audio voices in real time (at 44.1 kHz),

with each voice playing a distinct instrument.

To make it immediately audible when switching decoders, the **VME+ME** and **ME-only** modes

intentionally play two different compositions. A Solo mode is also available to

isolate and cycle through each instrument individually on either decoder.


### Pipeline Split (ME / VME)

Although VADPCM decoding carries a short sequential state dependency between

consecutive sub-frames, the bulk of the workload consists of independent linear filter operations.

To take advantage of this, the sample code's pipeline was designed accordingly.

It indeed decouples the two so that all heavy processing that can be grouped is executed in batches on the VME:

- **ME (Preparation & Grouping):** Unpacks the compressed 4-bit residuals across
all active voices and groups sub-frames by predictor into contiguous batches.

- **VME (Batch Pre-Computation):** Processes the heavy residual filter sums in
bulk to compute the state-independent portion of each sub-frame.

- **ME (Sequential State Propagation):** Resolves the minimal 2-sample IIR dependency
from sub-frame to sub-frame using the pre-computed VME results.

- **VME (Batch Sample Reconstruction):** Once states are known, reconstructs the
remaining samples for all voices in parallel batches with hardware rounding and 16-bit saturation.

- **ME (Final Mix):** Accumulates the decoded voices into the output buffer and
applies final gain normalization.


*Note*: As you can see, the data is processed using the VME's 24-bit data width

instead of 32-bit, thanks to the 64-bit internal accumulator and hardware rounding,

the loss in audio quality compared to the 32-bit reference is negligible (I think)
