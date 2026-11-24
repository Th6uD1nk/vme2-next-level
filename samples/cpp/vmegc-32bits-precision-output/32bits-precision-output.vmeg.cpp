#include <pspctrl.h>
#include <pspdisplay.h>
#include <pspkernel.h>
#include <psppower.h>
#include <me-core-mapper/me-core.h>
#include <me-core-mapper/vme-fu-opcodes.h>

PSP_MODULE_INFO("vme-acc-32", 0, 1, 1);
PSP_HEAP_SIZE_KB(-1024);
PSP_MAIN_THREAD_ATTR(PSP_THREAD_ATTR_VFPU | PSP_THREAD_ATTR_USER);
ME_LIB_SETUP_SIMPLE_SUSPEND_HANDLER();
meLibSetSharedUncached32(10);
#define meCounter (meLibSharedMemory[1])

void meLibOnProcess(void) {

}

int main() {

  meLibDefaultInit();
  pspDebugScreenInit();
  sceKernelExitGame();
  return 0;
}
