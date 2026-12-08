// vori.platform._apm._bundled — WebRTC's AEC3, as one CPython extension.
//
// This is the component `vori/platform/_apm/__init__.py` names first in
// BINDINGS. It exposes exactly the call shape `_apm._Adapter` already speaks
// (`AudioProcessingModule(aec_type=3, ...)`, `set_stream_format`,
// `set_reverse_stream_format`, `process_reverse_stream(bytes)`,
// `process_stream(bytes) -> bytes`, `set_stream_delay_ms`) so the wrapper,
// and both duplex units above it, are unchanged by its arrival.
//
// Underneath is freedesktop's webrtc-audio-processing 2.x (BSD-3-Clause),
// linked statically with its abseil, so the built module depends on nothing
// but the C/C++ runtime and the Python stable ABI. In 2.x the echo canceller
// *is* AEC3 — the legacy AEC and AECM paths are gone — which is the whole
// reason this is not the PyPI `webrtc_audio_processing` binding: that one
// vendors the 0.x tree and its `aec_type=3` branch is commented out
//.
//
// Built against the limited API (3.11+), so one artefact serves any
// interpreter the bundle might carry. Blocks are 10 ms of interleaved int16;
// the GIL is released for the processing itself, which runs on the audio
// callback thread.

#ifndef Py_LIMITED_API  // meson's limited_api: '3.11' sets it already
#define Py_LIMITED_API 0x030B0000
#endif
#define PY_SSIZE_T_CLEAN
#include <Python.h>

#include <cstdint>
#include <cstring>
#include <new>

#include "api/audio/audio_processing.h"
#include "api/scoped_refptr.h"

namespace {

struct Apm {
  PyObject_HEAD
  webrtc::AudioProcessing* apm;  // owned: one reference, released in dealloc
  int rate_in, ch_in, rate_out, ch_out;
  int rev_rate, rev_ch;
};

// AEC3 accepts these and nothing else (`_apm.SUPPORTED_RATES`).
bool rate_ok(int r) {
  return r == 8000 || r == 16000 || r == 32000 || r == 48000;
}

int Apm_init(PyObject* self_obj, PyObject* args, PyObject* kw) {
  Apm* self = reinterpret_cast<Apm*>(self_obj);
  static const char* names[] = {"aec_type", "enable_ns", "enable_agc",
                                "enable_vad", nullptr};
  int aec_type = 3, ns = 0, agc = 0, vad = 0;
  if (!PyArg_ParseTupleAndKeywords(args, kw, "|ippp", const_cast<char**>(names),
                                   &aec_type, &ns, &agc, &vad))
    return -1;
  if (aec_type != 3) {
    PyErr_Format(PyExc_ValueError,
                 "this component is AEC3 only; aec_type=%d was asked for "
                 "(webrtc-audio-processing 2.x has no legacy AEC or AECM)",
                 aec_type);
    return -1;
  }
  if (vad) {
    PyErr_SetString(PyExc_ValueError,
                    "webrtc-audio-processing 2.x has no voice activity "
                    "detector; enable_vad must be False");
    return -1;
  }
  webrtc::AudioProcessing::Config config;
  config.echo_canceller.enabled = true;
  config.echo_canceller.mobile_mode = false;
  config.noise_suppression.enabled = ns != 0;
  // Pinned, not left to the library default: moderate is the level vori
  // chose (`_apm.NS_LEVEL`); stronger levels clip the quiet ends of words.
  config.noise_suppression.level =
      webrtc::AudioProcessing::Config::NoiseSuppression::Level::kModerate;
  config.gain_controller1.enabled = agc != 0;
  config.high_pass_filter.enabled = true;

  rtc::scoped_refptr<webrtc::AudioProcessing> made =
      webrtc::AudioProcessingBuilder().SetConfig(config).Create();
  if (!made) {
    PyErr_SetString(PyExc_RuntimeError, "AudioProcessingBuilder().Create() "
                                        "returned no processor");
    return -1;
  }
  if (self->apm) self->apm->Release();
  self->apm = made.release();
  self->rate_in = self->rate_out = self->rev_rate = 16000;
  self->ch_in = self->ch_out = self->rev_ch = 1;
  return 0;
}

void Apm_dealloc(PyObject* self_obj) {
  Apm* self = reinterpret_cast<Apm*>(self_obj);
  if (self->apm) {
    self->apm->Release();
    self->apm = nullptr;
  }
  PyTypeObject* tp = Py_TYPE(self_obj);
  freefunc tp_free =
      reinterpret_cast<freefunc>(PyType_GetSlot(tp, Py_tp_free));
  tp_free(self_obj);
  Py_DECREF(tp);
}

bool live(Apm* self) {
  if (self->apm) return true;
  PyErr_SetString(PyExc_RuntimeError, "AudioProcessingModule is not initialised");
  return false;
}

PyObject* Apm_set_stream_format(PyObject* self_obj, PyObject* args) {
  Apm* self = reinterpret_cast<Apm*>(self_obj);
  int ri, ci, ro = -1, co = -1;
  if (!PyArg_ParseTuple(args, "ii|ii", &ri, &ci, &ro, &co)) return nullptr;
  if (ro < 0) ro = ri;
  if (co < 0) co = ci;
  if (!rate_ok(ri) || !rate_ok(ro) || ci < 1 || co < 1) {
    PyErr_Format(PyExc_ValueError, "unsupported stream format %d Hz x%d -> "
                 "%d Hz x%d", ri, ci, ro, co);
    return nullptr;
  }
  self->rate_in = ri; self->ch_in = ci; self->rate_out = ro; self->ch_out = co;
  Py_RETURN_NONE;
}

PyObject* Apm_set_reverse_stream_format(PyObject* self_obj, PyObject* args) {
  Apm* self = reinterpret_cast<Apm*>(self_obj);
  int r, c;
  if (!PyArg_ParseTuple(args, "ii", &r, &c)) return nullptr;
  if (!rate_ok(r) || c < 1) {
    PyErr_Format(PyExc_ValueError, "unsupported reverse format %d Hz x%d", r, c);
    return nullptr;
  }
  self->rev_rate = r; self->rev_ch = c;
  Py_RETURN_NONE;
}

PyObject* Apm_set_stream_delay_ms(PyObject* self_obj, PyObject* arg) {
  Apm* self = reinterpret_cast<Apm*>(self_obj);
  if (!live(self)) return nullptr;
  long ms = PyLong_AsLong(arg);
  if (ms == -1 && PyErr_Occurred()) return nullptr;
  self->apm->set_stream_delay_ms(static_cast<int>(ms));
  Py_RETURN_NONE;
}

// One 10 ms block through ProcessStream or ProcessReverseStream.
PyObject* run(Apm* self, PyObject* data, bool reverse) {
  if (!live(self)) return nullptr;
  const int rate_in = reverse ? self->rev_rate : self->rate_in;
  const int ch_in = reverse ? self->rev_ch : self->ch_in;
  const int rate_out = reverse ? self->rev_rate : self->rate_out;
  const int ch_out = reverse ? self->rev_ch : self->ch_out;
  const Py_ssize_t want = static_cast<Py_ssize_t>(rate_in / 100) * ch_in * 2;

  Py_buffer view;
  if (PyObject_GetBuffer(data, &view, PyBUF_SIMPLE) != 0) return nullptr;
  if (view.len != want) {
    PyBuffer_Release(&view);
    PyErr_Format(PyExc_ValueError, "a 10 ms block at %d Hz x%d is %zd bytes, "
                 "not %zd", rate_in, ch_in, want, view.len);
    return nullptr;
  }
  const Py_ssize_t out_len = static_cast<Py_ssize_t>(rate_out / 100) * ch_out * 2;
  PyObject* out = PyBytes_FromStringAndSize(nullptr, out_len);
  if (!out) {
    PyBuffer_Release(&view);
    return nullptr;
  }
  auto* src = static_cast<const int16_t*>(view.buf);
  auto* dst = reinterpret_cast<int16_t*>(PyBytes_AsString(out));
  int err;
  Py_BEGIN_ALLOW_THREADS
  webrtc::StreamConfig in_cfg(rate_in, ch_in);
  webrtc::StreamConfig out_cfg(rate_out, ch_out);
  err = reverse ? self->apm->ProcessReverseStream(src, in_cfg, out_cfg, dst)
                : self->apm->ProcessStream(src, in_cfg, out_cfg, dst);
  Py_END_ALLOW_THREADS
  PyBuffer_Release(&view);
  if (err != 0) {
    Py_DECREF(out);
    PyErr_Format(PyExc_RuntimeError, "%s returned error %d",
                 reverse ? "ProcessReverseStream" : "ProcessStream", err);
    return nullptr;
  }
  return out;
}

PyObject* Apm_process_stream(PyObject* self_obj, PyObject* data) {
  return run(reinterpret_cast<Apm*>(self_obj), data, false);
}

PyObject* Apm_process_reverse_stream(PyObject* self_obj, PyObject* data) {
  return run(reinterpret_cast<Apm*>(self_obj), data, true);
}

// AEC3's own ERLE estimate, or None before it has one. `_apm._Adapter`
// deliberately reports its own ratio instead (its erle_db docstring); this
// is here for diagnostics and the self-test, not for the report.
PyObject* Apm_echo_return_loss_enhancement(PyObject* self_obj, PyObject*) {
  Apm* self = reinterpret_cast<Apm*>(self_obj);
  if (!live(self)) return nullptr;
  webrtc::AudioProcessingStats s = self->apm->GetStatistics();
  if (!s.echo_return_loss_enhancement) Py_RETURN_NONE;
  return PyFloat_FromDouble(*s.echo_return_loss_enhancement);
}

PyMethodDef Apm_methods[] = {
    {"set_stream_format", Apm_set_stream_format, METH_VARARGS, nullptr},
    {"set_reverse_stream_format", Apm_set_reverse_stream_format, METH_VARARGS, nullptr},
    {"set_stream_delay_ms", Apm_set_stream_delay_ms, METH_O, nullptr},
    {"process_stream", Apm_process_stream, METH_O, nullptr},
    {"process_reverse_stream", Apm_process_reverse_stream, METH_O, nullptr},
    {"echo_return_loss_enhancement", Apm_echo_return_loss_enhancement,
     METH_NOARGS, nullptr},
    {nullptr, nullptr, 0, nullptr},
};

PyType_Slot Apm_slots[] = {
    {Py_tp_init, reinterpret_cast<void*>(Apm_init)},
    {Py_tp_dealloc, reinterpret_cast<void*>(Apm_dealloc)},
    {Py_tp_methods, Apm_methods},
    {Py_tp_doc, const_cast<char*>("WebRTC AEC3 (webrtc-audio-processing 2.x)")},
    {0, nullptr},
};

PyType_Spec Apm_spec = {
    "vori.platform._apm._bundled.AudioProcessingModule",
    sizeof(Apm), 0, Py_TPFLAGS_DEFAULT, Apm_slots,
};

int exec_module(PyObject* m) {
  PyObject* tp = PyType_FromSpec(&Apm_spec);
  if (!tp) return -1;
  if (PyModule_AddObject(m, "AudioProcessingModule", tp) != 0) {
    Py_DECREF(tp);
    return -1;
  }
  if (PyModule_AddStringConstant(m, "UPSTREAM", "webrtc-audio-processing " VORI_WAP_VERSION) != 0)
    return -1;
  if (PyModule_AddIntConstant(m, "AEC3", 1) != 0) return -1;
  return 0;
}

PyModuleDef_Slot module_slots[] = {
    {Py_mod_exec, reinterpret_cast<void*>(exec_module)},
    {0, nullptr},
};

PyModuleDef module_def = {
    PyModuleDef_HEAD_INIT, "_bundled",
    "WebRTC AEC3, built into the bundle at release time (BSD-3-Clause).",
    0, nullptr, module_slots, nullptr, nullptr, nullptr,
};

}  // namespace

PyMODINIT_FUNC PyInit__bundled(void) {
  return PyModuleDef_Init(&module_def);
}
