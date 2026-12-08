set -e
echo "== Debian $(cat /etc/debian_version)"
before=$(du -sx --block-size=1K / 2>/dev/null | cut -f1)
apt-get -qq update
apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-fra tesseract-ocr-eng \
  > /tmp/apt.txt 2>&1 || { cat /tmp/apt.txt; exit 1; }
grep -E "^(The following NEW|  )" /tmp/apt.txt | head -40
after=$(du -sx --block-size=1K / 2>/dev/null | cut -f1)
echo "== disk added: $(( (after - before) / 1024 )) MB"
dpkg-query -W -f='${Installed-Size}\t${Package}\t${Version}\n' | sort -rn | head -25
echo "== tesseract"
tesseract --version 2>&1 | head -12
tesseract --list-langs 2>&1
ldd /usr/bin/tesseract | awk '{print $1}' | tr '\n' ' '; echo
ls -la /usr/share/tesseract-ocr/*/tessdata/ 2>/dev/null | head
echo "== python"
pip install -q pypdfium2 pillow 2>&1 | tail -2
pip show pypdfium2 | grep -E "^(Version|License)"
python -c "import pypdfium2.version as v; print(v.PYPDFIUM_INFO, v.PDFIUM_INFO)" || true
du -sh /usr/local/lib/python3.12/site-packages/pypdfium2* | sort -h
python /probe/make.py
export OMP_THREAD_LIMIT=1
for f in /tmp/scan.png /tmp/scan.jpg; do
  echo "== native $f"; time tesseract "$f" - -l fra+eng --psm 3 2>&1
done
echo "== native stdin png"; tesseract - - -l fra+eng < /tmp/scan.png 2>&1
python /probe/render.py /tmp/scan.pdf /tmp/page.pgm
echo "== native pdf page"; tesseract /tmp/page.pgm - -l fra+eng 2>&1
echo "== native stdin pgm"; tesseract - - -l fra+eng < /tmp/page.pgm 2>&1
echo "== native C API png"; python /probe/capi.py /tmp/scan.png
echo "== native C API pgm"; python /probe/capi.py /tmp/page.pgm
if [ -x /qemu ]; then
  echo "== emulated Opteron_G5: tesseract"
  time /qemu -cpu Opteron_G5 /usr/bin/tesseract /tmp/scan.png - -l fra+eng 2>&1
  echo "== emulated Opteron_G5: pdfium"
  /qemu -cpu Opteron_G5 /usr/local/bin/python /probe/render.py /tmp/scan.pdf /tmp/page2.pgm
  cmp /tmp/page.pgm /tmp/page2.pgm && echo "same page, native and emulated"
  echo "== emulated: C API"
  time /qemu -cpu Opteron_G5 /usr/local/bin/python /probe/capi.py /tmp/scan.png
  echo "== emulated: AVX2 refused?"
  /qemu -cpu Opteron_G5 /usr/local/bin/python -c "print('python runs')"
fi
