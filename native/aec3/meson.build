# vori.platform._apm._bundled — the bundled AEC3 (design §2.11.9, FR-34).
#
# Built by CI, never at run time: the release lane runs this, drops the one
# module it produces into vori/platform/_apm/, and runtime_tree.verify()
# refuses a Windows or Linux tree without it. Sources are pinned by sha256
# in subprojects/*.wrap; webrtc-audio-processing and its abseil are both
# linked statically, so the artefact is a single file.
#
#   meson setup build --buildtype=release
#   meson compile -C build
#   python scripts/aec3_selftest.py build/_bundled.*
project('vori-aec3', 'cpp',
  version: '2.1',
  meson_version: '>= 1.3',
  default_options: ['cpp_std=c++20', 'buildtype=release', 'b_ndebug=true'])

py = import('python').find_installation(pure: false)

# c++20, not upstream's c++17: agc2/input_volume_stats_reporter.cc uses
# designated initializers, which GCC/Clang accept in c++17 as an extension
# and MSVC refuses below /std:c++20 (C7555).
wap = subproject('webrtc-audio-processing',
  default_options: ['default_library=static', 'warning_level=0', 'cpp_std=c++20'])
wap_dep = wap.get_variable('audio_processing_dep')

# Same flags the library itself was compiled with, so its headers see the
# platform it was built for (WEBRTC_WIN / WEBRTC_POSIX / WEBRTC_MAC).
cflags = []
host = host_machine.system()
if host == 'windows'
  cflags += ['-DWEBRTC_WIN', '-DNOMINMAX', '-D_USE_MATH_DEFINES']
elif host == 'darwin'
  cflags += ['-DWEBRTC_POSIX', '-DWEBRTC_MAC']
else
  cflags += ['-DWEBRTC_POSIX', '-DWEBRTC_LINUX']
endif
# This project's version is the pinned upstream's (subprojects/*.wrap).
cflags += ['-DVORI_WAP_VERSION="' + meson.project_version() + '"']

py.extension_module('_bundled', 'vori_aec3.cc',
  dependencies: [wap_dep],
  cpp_args: cflags,
  limited_api: '3.11',
  gnu_symbol_visibility: 'hidden')
