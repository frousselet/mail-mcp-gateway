"""Render the first page of a PDF to a greyscale PGM with pypdfium2, no Pillow."""
import sys
import time

import pypdfium2 as pdfium

began = time.time()
pdf = pdfium.PdfDocument(sys.argv[1])
page = pdf[0]
bitmap = page.render(scale=300 / 72, grayscale=True)
width, height, stride = bitmap.width, bitmap.height, bitmap.stride
buffer = bytes(bitmap.buffer)
rows = b"".join(buffer[y * stride : y * stride + width] for y in range(height))
with open(sys.argv[2], "wb") as out:
    out.write(b"P5\n%d %d\n255\n" % (width, height) + rows)
print(f"rendered {width}x{height}, {len(buffer) // (height or 1)} bytes a row "
      f"(stride {stride}), format {bitmap.format}, in {time.time() - began:.2f} s")
