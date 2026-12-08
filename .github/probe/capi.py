"""OCR through libtesseract's C API with ctypes: no tesseract program needed."""
import ctypes
import ctypes.util
import sys
import time

tess = ctypes.CDLL("libtesseract.so.5")
lept = ctypes.CDLL("libleptonica.so.6")
lept.pixReadMem.restype = ctypes.c_void_p
lept.pixReadMem.argtypes = [ctypes.c_char_p, ctypes.c_size_t]
lept.pixDestroy.argtypes = [ctypes.POINTER(ctypes.c_void_p)]
tess.TessVersion.restype = ctypes.c_char_p
tess.TessBaseAPICreate.restype = ctypes.c_void_p
tess.TessBaseAPIInit3.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_char_p]
tess.TessBaseAPISetImage2.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
tess.TessBaseAPIGetUTF8Text.restype = ctypes.c_void_p
tess.TessBaseAPIGetUTF8Text.argtypes = [ctypes.c_void_p]
tess.TessDeleteText.argtypes = [ctypes.c_void_p]
tess.TessBaseAPIEnd.argtypes = [ctypes.c_void_p]
tess.TessBaseAPIDelete.argtypes = [ctypes.c_void_p]
tess.TessBaseAPISetPageSegMode.argtypes = [ctypes.c_void_p, ctypes.c_int]

print("libtesseract", tess.TessVersion().decode())
data = open(sys.argv[1], "rb").read()
began = time.time()
api = tess.TessBaseAPICreate()
if tess.TessBaseAPIInit3(api, None, b"fra+eng") != 0:
    sys.exit("init failed")
pix = ctypes.c_void_p(lept.pixReadMem(data, len(data)))
if not pix.value:
    sys.exit("image not read")
tess.TessBaseAPISetImage2(api, pix)
text = tess.TessBaseAPIGetUTF8Text(api)
print(ctypes.string_at(text).decode("utf-8", "replace").strip())
tess.TessDeleteText(text)
lept.pixDestroy(ctypes.byref(pix))
tess.TessBaseAPIEnd(api)
tess.TessBaseAPIDelete(api)
print(f"in {time.time() - began:.2f} s")
