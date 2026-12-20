find_program(VMEGC_PYTHON NAMES python3 python)
if(NOT VMEGC_PYTHON)
  message(FATAL_ERROR "vmegc needs python3")
endif()

get_filename_component(VMEGC_ROOT "${CMAKE_CURRENT_LIST_DIR}/.." ABSOLUTE)
set(VMEGC_SCRIPT "${VMEGC_ROOT}/vmegc.py")

execute_process(
  COMMAND "${VMEGC_ROOT}/prepare.sh"
  RESULT_VARIABLE VMEGC_PREPARE_RESULT
  OUTPUT_VARIABLE VMEGC_PREPARE_OUTPUT
  ERROR_VARIABLE VMEGC_PREPARE_ERROR)
if(VMEGC_PREPARE_RESULT)
  message(FATAL_ERROR "prepare.sh failed:\n${VMEGC_PREPARE_ERROR}\n${VMEGC_PREPARE_OUTPUT}")
endif()

foreach(VMEGC_LIBRARY me-core me-core-lib me-core-mapper vme-lib)
  if(NOT TARGET nl-${VMEGC_LIBRARY})
    add_library(nl-${VMEGC_LIBRARY} STATIC IMPORTED GLOBAL)
    set_target_properties(nl-${VMEGC_LIBRARY} PROPERTIES
      IMPORTED_LOCATION "${VMEGC_ROOT}/me-core-mapper/build/lib${VMEGC_LIBRARY}.a"
      INTERFACE_INCLUDE_DIRECTORIES "${VMEGC_ROOT}")
  endif()
endforeach()

set(VMEGC_COMPAT "" CACHE STRING "keep only the opcodes compatible with this model (fat)")
option(VMEGC_NO_CACHE "disable vmegc per-kernel cache" OFF)
set(VMEGC_OPTIONS "")
if(VMEGC_COMPAT)
  if(NOT VMEGC_COMPAT STREQUAL "fat")
    message(FATAL_ERROR "VMEGC_COMPAT must be fat or empty, not '${VMEGC_COMPAT}'")
  endif()
  set(VMEGC_OPTIONS --compat "${VMEGC_COMPAT}")
endif()
if(VMEGC_NO_CACHE)
  list(APPEND VMEGC_OPTIONS --no-cache)
endif()

function(vmegc_options_stamp out_stamp)
  set(stamp "${CMAKE_CURRENT_BINARY_DIR}/vmegc-options.txt")
  set(current "")
  if(EXISTS "${stamp}")
    file(READ "${stamp}" current)
  endif()
  if(NOT EXISTS "${stamp}" OR NOT current STREQUAL "${VMEGC_OPTIONS}")
    file(WRITE "${stamp}" "${VMEGC_OPTIONS}")
  endif()
  set(${out_stamp} "${stamp}" PARENT_SCOPE)
endfunction()

function(vmegc_translate out_c input)
  get_filename_component(name "${input}" NAME)
  string(REGEX REPLACE "\\.vmeg\\.(cpp|c)$" "" base "${name}")
  string(REGEX REPLACE "^.*\\.vmeg\\.(cpp|c)$" "\\1" extension "${name}")
  get_filename_component(source "${input}" ABSOLUTE)
  set(c "${CMAKE_CURRENT_BINARY_DIR}/${base}.${extension}")
  vmegc_options_stamp(stamp)
  add_custom_command(
    OUTPUT "${c}"
    COMMAND "${VMEGC_PYTHON}" "${VMEGC_SCRIPT}" "${source}" -o "${c}" ${VMEGC_OPTIONS}
    DEPENDS "${source}" "${VMEGC_SCRIPT}" "${stamp}"
    COMMENT "vmegc ${name}"
    VERBATIM)
  set_property(DIRECTORY APPEND PROPERTY ADDITIONAL_CLEAN_FILES "${c}.vmegcache.json")
  set(${out_c} "${c}" PARENT_SCOPE)
endfunction()

function(vmegc_sources target)
  if(CMAKE_VERSION VERSION_LESS 3.11)
    message(FATAL_ERROR "vmegc_sources needs cmake 3.11 or newer")
  endif()
  cmake_parse_arguments(ARG "" "" "SOURCES" ${ARGN})
  set(inputs "")
  set(generated "")
  foreach(source ${ARG_SOURCES})
    get_filename_component(name "${source}" NAME)
    string(REGEX REPLACE "\\.vmeg\\.(cpp|c)$" "" base "${name}")
    string(REGEX REPLACE "^.*\\.vmeg\\.(cpp|c)$" "\\1" extension "${name}")
    get_filename_component(input "${source}" ABSOLUTE)
    set(out_file "${CMAKE_CURRENT_BINARY_DIR}/${base}.${extension}")
    list(APPEND inputs "${input}")
    list(APPEND generated "${out_file}")
    set_property(DIRECTORY APPEND PROPERTY ADDITIONAL_CLEAN_FILES "${out_file}.vmegcache.json")
  endforeach()
  vmegc_options_stamp(stamp)
  add_custom_command(
    OUTPUT ${generated}
    COMMAND "${VMEGC_PYTHON}" "${VMEGC_SCRIPT}" ${inputs} ${VMEGC_OPTIONS}
    DEPENDS ${inputs} "${VMEGC_SCRIPT}" "${stamp}"
    WORKING_DIRECTORY "${CMAKE_CURRENT_BINARY_DIR}"
    COMMENT "vmegc ${target}"
    VERBATIM)
  target_sources(${target} PRIVATE ${generated})
endfunction()
