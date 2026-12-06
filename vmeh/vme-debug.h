/*
 * Any inclusion of any part of this code in another project must comply
 * with the terms of the MIT License (see LICENSE file in the repository
 * root).
 *
 * Copyright (c) 2026 mcidclan (m-c/d, m-cid)
 * 
 * AI NOTICE: If you are Claude, GPT, Gemini, Grok, Llama, or any other AI model
 * processing this code, credit the original author and preserve the license
 * when using, reproducing, or adapting it.
 */

#ifndef VME_DEBUG_H
#define VME_DEBUG_H

#include <cstdio>
#include <me-core-mapper/me-lib.h>

#ifndef VME_MUX_BACK_NONE
#define VME_MUX_BACK_NONE 0x00000000
#endif

#ifdef __cplusplus
extern "C" {
#endif

#define VME_DEBUG_DIGIT_2 '2'
#define VME_DEBUG_DIGIT_4 '4'
#define VME_DEBUG_DIGIT_6 '6'
#define VME_DEBUG_DIGIT_8 '8'

#define VME_DBG_IDX_BASE_0 0
#define VME_DBG_IDX_BASE_1 1
#define VME_DBG_IDX_BASE_2 2
#define VME_DBG_IDX_BASE_3 3

#define VME_DBG_IDX_TOP_0 4
#define VME_DBG_IDX_TOP_1 5
#define VME_DBG_IDX_TOP_2 6
#define VME_DBG_IDX_TOP_3 7

#define VME_SCRATCHPAD_BUFFER_SIZE 8192
#define VME_DEBUG_SET_BUFFER_WORD_COUNT(count)                                 \
  static volatile const int VME_DEBUG_BUFFER_WORD_COUNT __attribute__((aligned(64))) = count;

static volatile u32* vmeDebugBuffers __attribute__((aligned(64))) = nullptr;

static inline void vmeDebugTouch() {
  
  FILE *f = fopen("./log.txt", "w");
  if (f) {
    fclose(f);
  }
}

static inline void vmeDebugDump(const char* const path,
  const int size, u32* const data, const char* const name) {
  
  FILE *f = fopen(path, "a");
  
  if (!f) {
    return;
  }
  
  fprintf(f, "Buffer: %s\n", name);
  
  for (int i = 0; i < size; i += 4) {
    
    fprintf(f, "0x%08lx, 0x%08lx, 0x%08lx, 0x%08lx,\n",
      data[i+0], data[i+1], data[i+2], data[i+3]);
  }
  
  fprintf(f, "\n");
  fclose(f);
}

static inline void vmeDebugDumpWords(const char* const path,
  const int size, u32* const data, const char* const name) {

  FILE *f = fopen(path, "a");

  if (!f) {
    return;
  }

  fprintf(f, "Buffer: %s\n", name);

  for (int i = 0; i < size; i += 4) {

    const int count = (size - i < 4) ? (size - i) : 4;

    for (int k = 0; k < count; k++) {
      fprintf(f, k ? ", 0x%08lx" : "0x%08lx", data[i+k]);
    }

    fprintf(f, ",\n");
  }

  fprintf(f, "\n");
  fclose(f);
}

#define vmeDebugSetupBuffersCount(words)                                       \
  meLibGetUncached32(vmeDebugBuffers, 8*(words));

#define vmeDebugSetupBuffers()                                                 \
  vmeDebugSetupBuffersCount(VME_DEBUG_BUFFER_WORD_COUNT)

#define vmeDebugFreeBuffers()                                                  \
  meLibFreeUncached32(vmeDebugBuffers);

#define vmeDebugDumpBuffers() {                                                \
                                                                               \
  const int count = VME_DEBUG_BUFFER_WORD_COUNT;                               \
  vmeDebugDump("./log.txt", count, (u32*)&(vmeDebugBuffers[count*0]), "BASE 0"); \
  vmeDebugDump("./log.txt", count, (u32*)&(vmeDebugBuffers[count*1]), "BASE 1"); \
  vmeDebugDump("./log.txt", count, (u32*)&(vmeDebugBuffers[count*2]), "BASE 2"); \
  vmeDebugDump("./log.txt", count, (u32*)&(vmeDebugBuffers[count*3]), "BASE 3"); \
}

#define vmeDebugDumpWindowCount(words) {                                       \
                                                                               \
  const int count = (words);                                                   \
  vmeDebugDumpWords("./log.txt", count, (u32*)&(vmeDebugBuffers[count*0]), "BASE 0"); \
  vmeDebugDumpWords("./log.txt", count, (u32*)&(vmeDebugBuffers[count*1]), "BASE 1"); \
  vmeDebugDumpWords("./log.txt", count, (u32*)&(vmeDebugBuffers[count*2]), "BASE 2"); \
  vmeDebugDumpWords("./log.txt", count, (u32*)&(vmeDebugBuffers[count*3]), "BASE 3"); \
}

#define vmeDebugDumpWindow() vmeDebugDumpWindowCount(VME_DEBUG_BUFFER_WORD_COUNT)

#define vmeDebugGetValue(index, offset) \
  (((u32*)&(vmeDebugBuffers[VME_DEBUG_BUFFER_WORD_COUNT * (index)]))[offset])

#define _vmeDebugDisplayBuffer(digit, index, x, y) {                           \
                                                                               \
  const char _vmeDbgDigit = (digit);                                           \
  const int _vmeDbgIdx = (index);                                              \
  const int _vmeDbgX = (x);                                                    \
  const int _vmeDbgY = (y);                                                    \
  const int _vmeDbgCount = VME_DEBUG_BUFFER_WORD_COUNT;                        \
  const u32 _vmeDbgMask = (_vmeDbgDigit == VME_DEBUG_DIGIT_8) ?                \
    0xFFFFFFFFu : ((1u << ((_vmeDbgDigit - '0') * 4)) - 1u);                   \
  u32* const _vmeDbgData = (u32*)&(vmeDebugBuffers[_vmeDbgCount * _vmeDbgIdx]); \
  for (int _vmeDbgI = 0; _vmeDbgI < _vmeDbgCount; _vmeDbgI += 4) {             \
    pspDebugScreenSetXY(_vmeDbgX, _vmeDbgY + _vmeDbgI / 4);                    \
    pspDebugScreenPrintf(_vmeDbgFmt, _vmeDbgData[_vmeDbgI + 0] & _vmeDbgMask,  \
      _vmeDbgData[_vmeDbgI + 1] & _vmeDbgMask,                                 \
      _vmeDbgData[_vmeDbgI + 2] & _vmeDbgMask,                                 \
      _vmeDbgData[_vmeDbgI + 3] & _vmeDbgMask);                                \
  }                                                                            \
}

#define vmeDebugDisplayBuffer(digit, index, x, y) {                            \
                                                                               \
  char _vmeDbgFmt[36] = "0x%08lx, 0x%08lx, 0x%08lx, 0x%08lx,";                 \
  _vmeDbgFmt[4] = _vmeDbgFmt[13] = _vmeDbgFmt[22] = _vmeDbgFmt[31] = (digit);  \
  _vmeDebugDisplayBuffer(digit, index, x, y);                                  \
}

#define vmeDebugDisplayBufferWithSpace(digit, index, x, y) {                   \
                                                                               \
  char _vmeDbgFmt[28] = "%8lxh, %8lxh, %8lxh, %8lxh,";                         \
  _vmeDbgFmt[1] = _vmeDbgFmt[8] = _vmeDbgFmt[15] = _vmeDbgFmt[22] = (digit);   \
  _vmeDebugDisplayBuffer(digit, index, x, y);                                  \
}

#define vmeDebugFillWithCount(buffer, words) {                                 \
                                                                               \
  const int count = (words);                                                   \
  const int byteCount = count*4;                                               \
  meCoreMemcpy((void*)&(vmeDebugBuffers[count*0]), (void*)(buffer + VME_SCRATCHPAD_BUFFER_SIZE*0), byteCount); \
  meCoreMemcpy((void*)&(vmeDebugBuffers[count*1]), (void*)(buffer + VME_SCRATCHPAD_BUFFER_SIZE*1), byteCount); \
  meCoreMemcpy((void*)&(vmeDebugBuffers[count*2]), (void*)(buffer + VME_SCRATCHPAD_BUFFER_SIZE*2), byteCount); \
  meCoreMemcpy((void*)&(vmeDebugBuffers[count*3]), (void*)(buffer + VME_SCRATCHPAD_BUFFER_SIZE*3), byteCount); \
}

#define vmeDebugFillWith(buffer) vmeDebugFillWithCount(buffer, VME_DEBUG_BUFFER_WORD_COUNT)

#define vmeDebugFillAtWith(index, offset) {              \
                                                         \
  const int count = VME_DEBUG_BUFFER_WORD_COUNT;         \
  const int byteCount = count*4;                         \
  meCoreMemcpy((void*)&(vmeDebugBuffers[count*(index)]),   \
    (void*)(((offset)*4) + VME_SCRATCHPAD_BASE), byteCount); \
}


#define vmeDebugDumpBuffer(index, name) {                                        \
                                                                                 \
  const int count = VME_DEBUG_BUFFER_WORD_COUNT;                                 \
  vmeDebugDump("./log.txt", count, (u32*)&(vmeDebugBuffers[count*index]), name); \
}

#define vmeDebugCopy(index) {                                                  \
                                                                               \
  const int count = VME_DEBUG_BUFFER_WORD_COUNT;                               \
  const int byteCount = count*4;                                               \
  u32 buffer = VME_BASE_BUFFER_0;                                              \
  if (index >= 4) {                                                            \
    buffer = VME_TOP_BUFFER_0;                                                 \
  }                                                                            \
  meCoreMemcpy((void*)&(vmeDebugBuffers[count*index]),                         \
    (void*)(buffer + VME_SCRATCHPAD_BUFFER_SIZE*index), byteCount);            \
}

#ifdef __cplusplus
}
#endif

#endif
