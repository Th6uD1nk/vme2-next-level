cmake_minimum_required(VERSION 3.11)
set(CMAKE_TOOLCHAIN_FILE "$ENV{PSPDEV}/psp/share/pspdev.cmake" CACHE PATH "toolchain file")
project(vme-32bits-precision-output C CXX ASM)

include(../../../cmake/vmegc.cmake)

add_executable(vme-acc)
vmegc_sources(vme-acc SOURCES ${CMAKE_CURRENT_SOURCE_DIR}/32bits-precision-output.vmeg.cpp)
target_include_directories(vme-acc PRIVATE ../../../me-vme-samples)
target_compile_options(vme-acc PRIVATE -Os -G0 -Wall -fno-pic $<$<COMPILE_LANGUAGE:CXX>:-std=c++11 -fno-rtti -fno-exceptions>)
target_link_libraries(vme-acc
  nl-me-core nl-me-core-lib nl-vme-lib
  psppower pspge pspdisplay pspctrl pspdebug
)
create_pbp_file(TARGET vme-acc TITLE "MAC, 32-bit Output" BUILD_PRX)
