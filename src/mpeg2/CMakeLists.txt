# The movies' MPEG-2 decoder on Android (mpeg2_decoder.h; docs/ANDROID.md "Speed and memory"): libmpeg2 - Ittiam's,
# AOSP's external/libmpeg2, Apache-2.0 (its LICENSE / NOTICE) - built from its arm64 source list (its Android.bp's
# "arm64" rule; its own CMakeLists.txt builds the x86 code only), and a small wrapper. A library of its own, as vcs_disc
# for libchdr: libmpeg2's include folders reach mpeg2_decoder.cpp only, never the generated code's compile commands.
include(FetchContent)
enable_language(ASM)

# pinned by tag like every other library here (tools/deps.py clones with --branch <tag>); SOURCE_SUBDIR names a folder
# that does not exist, so its own CMakeLists.txt is not run
FetchContent_Declare(
    libmpeg2
    GIT_REPOSITORY "https://github.com/ittiam-systems/libmpeg2.git"
    GIT_TAG "v1.3.0"
    GIT_SHALLOW TRUE
    SOURCE_SUBDIR "not-built-by-its-own-cmake"
)
FetchContent_MakeAvailable(libmpeg2)
set(_m "${libmpeg2_SOURCE_DIR}")

add_library(vcs_libmpeg2 STATIC
    "${_m}/common/icv_sad.c"
    "${_m}/common/icv_variance.c"
    "${_m}/common/ideint.c"
    "${_m}/common/ideint_cac.c"
    "${_m}/common/ideint_debug.c"
    "${_m}/common/ideint_function_selector_generic.c"
    "${_m}/common/ideint_utils.c"
    "${_m}/common/impeg2_buf_mgr.c"
    "${_m}/common/impeg2_disp_mgr.c"
    "${_m}/common/impeg2_format_conv.c"
    "${_m}/common/impeg2_globals.c"
    "${_m}/common/impeg2_idct.c"
    "${_m}/common/impeg2_inter_pred.c"
    "${_m}/common/impeg2_job_queue.c"
    "${_m}/common/impeg2_mem_func.c"
    "${_m}/common/ithread.c"
    "${_m}/decoder/impeg2d_api_main.c"
    "${_m}/decoder/impeg2d_bitstream.c"
    "${_m}/decoder/impeg2d_d_pic.c"
    "${_m}/decoder/impeg2d_debug.c"
    "${_m}/decoder/impeg2d_dec_hdr.c"
    "${_m}/decoder/impeg2d_decoder.c"
    "${_m}/decoder/impeg2d_deinterlace.c"
    "${_m}/decoder/impeg2d_function_selector_generic.c"
    "${_m}/decoder/impeg2d_globals.c"
    "${_m}/decoder/impeg2d_i_pic.c"
    "${_m}/decoder/impeg2d_mc.c"
    "${_m}/decoder/impeg2d_mv_dec.c"
    "${_m}/decoder/impeg2d_pic_proc.c"
    "${_m}/decoder/impeg2d_pnb_pic.c"
    "${_m}/decoder/impeg2d_vld.c"
    "${_m}/decoder/impeg2d_vld_tables.c"
    # arm64 (Android.bp)
    "${_m}/common/arm/ideint_function_selector.c"
    "${_m}/common/arm/ideint_function_selector_av8.c"
    "${_m}/common/armv8/icv_sad_av8.s"
    "${_m}/common/armv8/icv_variance_av8.s"
    "${_m}/common/armv8/ideint_cac_av8.s"
    "${_m}/common/armv8/ideint_spatial_filter_av8.s"
    "${_m}/common/armv8/impeg2_format_conv.s"
    "${_m}/common/armv8/impeg2_idct.s"
    "${_m}/common/armv8/impeg2_inter_pred.s"
    "${_m}/common/armv8/impeg2_mem_func.s"
    "${_m}/common/armv8/impeg2_neon_macros.s"
    "${_m}/decoder/arm/impeg2d_function_selector.c"
    "${_m}/decoder/arm/impeg2d_function_selector_av8.c"
)
target_include_directories(vcs_libmpeg2 PUBLIC "${_m}/common" "${_m}/decoder"
                                        PRIVATE "${_m}/common/armv8" "${_m}/decoder/arm"
                                                "${CMAKE_CURRENT_SOURCE_DIR}/aosp") # log/log.h
target_compile_definitions(vcs_libmpeg2 PRIVATE _LIB MULTICORE ANDROID ARMV8 DISABLE_NEONINTR ARM ARMGCC
                                                DEFAULT_ARCH=D_ARCH_ARMV8_GENERIC)
target_compile_options(vcs_libmpeg2 PRIVATE $<$<COMPILE_LANGUAGE:C>:-O3 -w>)
set_property(TARGET vcs_libmpeg2 PROPERTY POSITION_INDEPENDENT_CODE ON)

add_library(vcs_mpeg2 STATIC mpeg2_decoder.cpp)
target_include_directories(vcs_mpeg2 PUBLIC "${CMAKE_SOURCE_DIR}/src")
target_link_libraries(vcs_mpeg2 PRIVATE vcs_libmpeg2)
