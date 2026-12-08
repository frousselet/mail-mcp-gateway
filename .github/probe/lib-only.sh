set -e
before=$(du -sx --block-size=1K / 2>/dev/null | cut -f1)
apt-get -qq update
apt-get install -y --no-install-recommends libtesseract5 tesseract-ocr-fra tesseract-ocr-eng \
  > /tmp/apt.txt 2>&1 || { cat /tmp/apt.txt; exit 1; }
sed -n '/The following NEW/,/upgraded/p' /tmp/apt.txt
after=$(du -sx --block-size=1K / 2>/dev/null | cut -f1)
echo "== library only, disk added: $(( (after - before) / 1024 )) MB"
ls /usr/share/tesseract-ocr/5/tessdata/
apt-cache depends libtesseract5 | head -30
