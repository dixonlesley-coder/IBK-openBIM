"""Import checks in a bounded child; diagnostic output contains no secrets."""
import importlib
import importlib.metadata
import json
import os
import sys

LIBRARIES = {
    "pypdfium2": "pypdfium2", "pdfplumber": "pdfplumber",
    "rapidocr_onnxruntime": "rapidocr_onnxruntime", "ezdxf": "ezdxf", "fonttools": "fontTools",
    "shapely": "shapely", "numpy": "numpy",
}
OPTIONAL_LIBRARIES = frozenset({"rapidocr_onnxruntime"})


def main():
    libraries = {}
    for distribution, module in LIBRARIES.items():
        is_optional = distribution in OPTIONAL_LIBRARIES
        try:
            importlib.import_module(module)
            entry = {"imports_ok": True, "version": importlib.metadata.version(distribution)}
            if is_optional:
                entry["optional"] = True
            libraries[distribution] = entry
        except Exception as error:
            entry = {"imports_ok": False, "error": type(error).__name__}
            if is_optional:
                entry["optional"] = True
                entry["status"] = "optional_not_installed"
            libraries[distribution] = entry
    readers = {}
    for name, module in {
        "visible": "backend.reading.sidecar.visible_pdf",   # public-build: optional
        "ink": "backend.reading.sidecar.ink_text",   # public-build: optional
    }.items():
        try:
            importlib.import_module(module)
            if name == "ink":
                # read_words imports these lazily. Importing the RPC handler
                # alone does not prove that its document reader can start.
                importlib.import_module("backend.pdfdoc")
                from backend.reading.inktext import Reader
                Reader()
            readers[name] = True
        except Exception:
            readers[name] = False
    # on-device OCR uses backend/os_ocr.py in Node when AI vision is unavailable
    models = {"status": "not_installed"}
    ok = all(info.get("imports_ok", False) for name, info in libraries.items() if name not in OPTIONAL_LIBRARIES)
    print(json.dumps({"ok": ok, "python": sys.executable, "libraries": libraries, "readers": readers, "ocr_models": models}))


if __name__ == "__main__":
    main()
