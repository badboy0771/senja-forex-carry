#!/usr/bin/env python3
"""Entrypoint sandbox untuk entri Senja Forex Carry (predicted-forex-week-01).

Harness program/v1 menjalankan berkas ini secara offline. Tugasnya tunggal:
menyalin PREDICTED.json yang duduk di sebelah berkas ini (atau di direktori
yang ditunjuk MAKEFUN_BOT_DIR) ke direktori keluaran harness, byte demi byte
tanpa menyentuh isinya. Bot trading live-nya adalah bot.py dan berjalan di
mesin pemilik, bukan di sandbox ini.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

NAMA_BERKAS = "PREDICTED.json"
UKURAN_CHUNK = 65536


def direktori_sumber() -> Path:
    """Folder tempat PREDICTED.json berada; default folder berkas ini."""
    dari_env = os.environ.get("MAKEFUN_BOT_DIR", "").strip()
    if dari_env:
        return Path(dari_env)
    return Path(__file__).resolve().parent


def direktori_tujuan() -> Path:
    """Folder keluaran harness; argumen CLI pertama menang atas env."""
    if len(sys.argv) > 1 and sys.argv[1].strip():
        return Path(sys.argv[1].strip())
    dari_env = os.environ.get("MAKEFUN_OUTPUT_DIR", "").strip()
    if dari_env:
        return Path(dari_env)
    return Path("/output")


def salin_persis(sumber: Path, tujuan: Path) -> int:
    """Salin isi sumber ke tujuan apa adanya; kembalikan jumlah byte."""
    total = 0
    with sumber.open("rb") as masuk, tujuan.open("wb") as keluar:
        while True:
            potongan = masuk.read(UKURAN_CHUNK)
            if not potongan:
                break
            keluar.write(potongan)
            total += len(potongan)
    # Grader berjalan sebagai user lain: berkas hasil harus bisa dibaca umum.
    os.chmod(tujuan, 0o644)
    return total


def main() -> int:
    sumber = direktori_sumber() / NAMA_BERKAS
    if not sumber.is_file():
        print(f"galat: {sumber} tidak ditemukan", file=sys.stderr)
        return 1
    folder_tujuan = direktori_tujuan()
    try:
        folder_tujuan.mkdir(parents=True, exist_ok=True)
        tujuan = folder_tujuan / NAMA_BERKAS
        jumlah = salin_persis(sumber, tujuan)
    except OSError as exc:
        print(f"galat: gagal menyalin {NAMA_BERKAS}: {exc}", file=sys.stderr)
        return 1
    if jumlah == 0:
        print(f"galat: {sumber} kosong", file=sys.stderr)
        return 1
    ukuran_sumber = sumber.stat().st_size
    if jumlah != ukuran_sumber:
        print(f"galat: hasil salinan {jumlah} byte, sumber {ukuran_sumber} byte",
              file=sys.stderr)
        return 1
    print(f"{NAMA_BERKAS} tersalin ({jumlah} byte) ke {tujuan}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
