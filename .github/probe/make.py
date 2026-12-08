"""A page of text as a picture, and the same picture as an image-only PDF (a scan)."""
from PIL import Image, ImageDraw, ImageFont

LINES = [
    "Facture n° 2026-118",
    "Électricité de novembre : montant à payer 84,50 €",
    "à régler avant le 15 décembre 2026.",
    "Your parcel will be delivered on Thursday.",
]
image = Image.new("L", (2480, 1200), 255)  # A4 width at 300 dpi
draw = ImageDraw.Draw(image)
font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 56)
for i, line in enumerate(LINES):
    draw.text((150, 150 + i * 120), line, fill=0, font=font)
image.save("/tmp/scan.png")
image.convert("RGB").save("/tmp/scan.jpg", quality=85)
image.save("/tmp/scan.pdf", resolution=300)
print("made /tmp/scan.png, /tmp/scan.jpg, /tmp/scan.pdf")
