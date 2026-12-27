#!/usr/bin/env python3
"""Senja Forex Carry — bot live predicted.gg untuk predicted-forex-week-01.

Strategi ringkas
----------------
Enam pasangan mayor MASSIVE_FX (EUR-USD, GBP-USD, AUD-USD, USD-CAD,
USD-CHF, EUR-GBP) diperdagangkan long/short mengikuti tren lambat. Sinyal
tiap pasangan dihitung dari candle 1 jam Kraken publik: selisih EMA 12 jam
terhadap EMA 48 jam dicampur momentum 24 jam, lalu dilewatkan tanh dengan
skala 0,15% khas gerak forex harian, sehingga target posisi bergerak kontinu
antara -6% dan +6% equity. EUR-GBP dicoba langsung dari pair EURGBP Kraken;
bila Kraken tidak menyediakannya, serinya diturunkan sebagai rasio
EUR-USD / GBP-USD per timestamp yang sama.

Pengaman: gross dibatasi 20% equity, target di bawah 2% dianggap nol, satu
order maksimal irisan 2% equity, band rebalance 0,8%, cooldown 30 menit
setelah order diterima (boleh dilewati saat membangun dari nol), cooldown
25 menit setelah order ditolak, drawdown harian 0,8% dari peak memicu
flatten + jeda sisa hari UTC, dan kalender memaksa flat melewati tutup
Tahun Baru serta menjelang akhir race.

Setiap order membawa client_order_id "mf1.<RACE_COMMIT8>.<seq>" dengan seq
monoton yang persisten di STATE_FILE. Kunci API hanya dibaca dari env
CT_API_KEY dan tidak pernah dicetak.
"""

from __future__ import annotations

import json
import math
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

# --- konstanta strategi ---------------------------------------------------
PASANGAN = [
    # (simbol predicted.gg, pair Kraken untuk OHLC)
    ("EUR-USD.MASSIVE_FX", "EURUSD"),
    ("GBP-USD.MASSIVE_FX", "GBPUSD"),
    ("AUD-USD.MASSIVE_FX", "AUDUSD"),
    ("USD-CAD.MASSIVE_FX", "USDCAD"),
    ("USD-CHF.MASSIVE_FX", "USDCHF"),
    ("EUR-GBP.MASSIVE_FX", "EURGBP"),
]
EMA_CEPAT_JAM = 12
EMA_LAMBAT_JAM = 48
MOMENTUM_JAM = 24
BOBOT_EMA = 0.6
BOBOT_MOMENTUM = 0.4
SKALA_TANH = 0.0015          # 0,15%: gerak forex yang sudah berarti
TARGET_MAKS = 0.06           # 6% equity per pasangan
GROSS_MAKS = 0.20            # 20% equity total
TARGET_MINIMUM = 0.02        # di bawah 2% dianggap nol
IRISAN_ORDER_MAKS = 0.02     # satu order maksimal 2% equity
BAND_REBALANCE = 0.008       # abaikan selisih di bawah 0,8% equity
COOLDOWN_OK_DETIK = 30 * 60
COOLDOWN_GAGAL_DETIK = 25 * 60
DRAWDOWN_HARIAN = 0.008      # 0,8% dari peak equity hari UTC berjalan
JEDA_SIKLUS_DETIK = 300

# Jendela wajib flat (UTC): tutup Tahun Baru s.d. reopen, lalu akhir race.
JENDELA_FLAT = [
    (datetime(2026, 12, 31, 21, 0, tzinfo=timezone.utc),
     datetime(2027, 1, 3, 22, 0, tzinfo=timezone.utc)),
    (datetime(2027, 1, 4, 21, 0, tzinfo=timezone.utc),
     datetime(2027, 1, 5, 0, 0, tzinfo=timezone.utc)),
]

AGEN_PENGGUNA = "senja-forex-carry/1.0"


def cap(waktu: datetime, pesan: str) -> None:
    print(f"[{waktu.strftime('%Y-%m-%dT%H:%M:%SZ')}] {pesan}", flush=True)


# --- lapisan HTTP ----------------------------------------------------------

def ambil_json(url: str, kunci: str | None = None, payload: dict | None = None) -> dict:
    badan = None if payload is None else json.dumps(payload).encode("utf-8")
    kepala = {"Accept": "application/json", "User-Agent": AGEN_PENGGUNA}
    if badan is not None:
        kepala["Content-Type"] = "application/json"
    if kunci:
        kepala["Authorization"] = f"Bearer {kunci}"
    permintaan = urllib.request.Request(url, data=badan, headers=kepala,
                                        method="POST" if badan else "GET")
    try:
        with urllib.request.urlopen(permintaan, timeout=30) as jawaban:
            return json.loads(jawaban.read().decode("utf-8"))
    except urllib.error.HTTPError as galat:
        isi = galat.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"HTTP {galat.code} {url.rsplit('/', 2)[-1]}: {isi[:300]}") from galat


# --- harga Kraken ----------------------------------------------------------

def candle_kraken(pair: str) -> list[tuple[int, float]]:
    """Deret (timestamp, close) candle 1 jam dari Kraken publik."""
    url = f"https://api.kraken.com/0/public/OHLC?pair={pair}&interval=60"
    dokumen = ambil_json(url)
    hasil = dokumen.get("result") or {}
    deret = None
    for nama, nilai in hasil.items():
        if nama != "last" and isinstance(nilai, list):
            deret = nilai
            break
    if not deret:
        pesan = ", ".join(dokumen.get("error") or []) or "tanpa hasil"
        raise RuntimeError(f"Kraken {pair}: {pesan}")
    titik = []
    for baris in deret:
        try:
            titik.append((int(baris[0]), float(baris[4])))
        except (TypeError, ValueError, IndexError):
            continue
    titik = [(t, c) for t, c in titik if c > 0 and math.isfinite(c)]
    if len(titik) < EMA_LAMBAT_JAM + 2:
        raise RuntimeError(f"Kraken {pair}: candle kurang ({len(titik)})")
    return titik


def seri_eur_gbp(cache: dict[str, list[tuple[int, float]]]) -> list[tuple[int, float]]:
    """EUR-GBP langsung bila ada; kalau tidak, rasio EUR-USD/GBP-USD."""
    try:
        return candle_kraken("EURGBP")
    except Exception:
        eur = dict(cache.get("EUR-USD.MASSIVE_FX") or candle_kraken("EURUSD"))
        gbp = dict(cache.get("GBP-USD.MASSIVE_FX") or candle_kraken("GBPUSD"))
        bersama = sorted(set(eur) & set(gbp))
        deret = [(t, eur[t] / gbp[t]) for t in bersama if gbp[t] > 0]
        if len(deret) < EMA_LAMBAT_JAM + 2:
            raise RuntimeError("EUR-GBP turunan: candle bersama kurang")
        return deret


def ema(nilai: list[float], periode: int) -> float:
    alfa = 2.0 / (periode + 1.0)
    hasil = nilai[0]
    for v in nilai[1:]:
        hasil = alfa * v + (1.0 - alfa) * hasil
    return hasil


def fraksi_target(closes: list[float]) -> float:
    """Target posisi sebagai fraksi equity, kontinu di [-TARGET_MAKS, +]."""
    jendela = closes[-(EMA_LAMBAT_JAM * 3):]
    cepat = ema(jendela, EMA_CEPAT_JAM)
    lambat = ema(jendela, EMA_LAMBAT_JAM)
    if lambat <= 0:
        return 0.0
    selisih_ema = (cepat - lambat) / lambat
    acuan = closes[-1 - MOMENTUM_JAM] if len(closes) > MOMENTUM_JAM else closes[0]
    momentum = closes[-1] / acuan - 1.0 if acuan > 0 else 0.0
    gabungan = BOBOT_EMA * selisih_ema + BOBOT_MOMENTUM * momentum
    target = TARGET_MAKS * math.tanh(gabungan / SKALA_TANH)
    if abs(target) < TARGET_MINIMUM:
        return 0.0
    return target


def nilai_satuan_usd(simbol: str, harga: float, harga_gbp_usd: float | None) -> float:
    """Nilai USD satu unit mata uang dasar pasangan ini."""
    dasar, _, kuotasi = simbol.split(".")[0].partition("-")
    if kuotasi == "USD":
        return harga
    if dasar == "USD":
        return 1.0
    # Cross tanpa USD (EUR-GBP): harga dalam GBP, dikonversi via GBP-USD.
    if harga_gbp_usd and harga_gbp_usd > 0:
        return harga * harga_gbp_usd
    raise RuntimeError(f"{simbol}: tidak ada kurs konversi ke USD")


# --- state persisten -------------------------------------------------------

class State:
    def __init__(self, jalur: str) -> None:
        self.jalur = jalur
        self.seq = int(time.time())
        self.hari_peak = ""
        self.peak_equity = 0.0
        self.hari_jeda = ""
        self.terakhir_ok: dict[str, float] = {}
        self.terakhir_gagal: dict[str, float] = {}
        self.fills_seen = 0
        self.muat()

    def muat(self) -> None:
        try:
            with open(self.jalur, "r", encoding="utf-8") as berkas:
                data = json.load(berkas)
        except (OSError, ValueError):
            return
        if not isinstance(data, dict):
            return
        # Seq lama diteruskan apa adanya; tidak pernah mundur ke angka kecil.
        if isinstance(data.get("seq"), int) and data["seq"] > 0:
            self.seq = max(self.seq, data["seq"]) if data["seq"] > 10**9 else data["seq"]
        self.hari_peak = str(data.get("peak_day") or "")
        self.peak_equity = float(data.get("peak_equity") or 0.0)
        self.hari_jeda = str(data.get("paused_day") or "")
        self.terakhir_ok = {str(k): float(v) for k, v in (data.get("last_ok") or {}).items()}
        self.terakhir_gagal = {str(k): float(v) for k, v in (data.get("last_fail") or {}).items()}
        self.fills_seen = int(data.get("fills_seen") or 0)

    def simpan(self) -> None:
        data = {
            "seq": self.seq,
            "peak_day": self.hari_peak,
            "peak_equity": self.peak_equity,
            "paused_day": self.hari_jeda,
            "last_ok": self.terakhir_ok,
            "last_fail": self.terakhir_gagal,
            "fills_seen": self.fills_seen,
        }
        folder = os.path.dirname(os.path.abspath(self.jalur))
        os.makedirs(folder, exist_ok=True)
        with open(self.jalur, "w", encoding="utf-8") as berkas:
            json.dump(data, berkas, indent=2, sort_keys=True)
            berkas.write("\n")
        os.chmod(self.jalur, 0o644)


# --- bot -------------------------------------------------------------------

class Bot:
    def __init__(self) -> None:
        self.basis = (os.environ.get("PREDICTED_API_URL", "").strip()
                      or os.environ.get("CT_API_URL", "").strip()
                      or "https://api.predicted.gg").rstrip("/")
        self.kunci = os.environ.get("CT_API_KEY", "").strip()
        if not self.kunci:
            raise RuntimeError("CT_API_KEY belum diisi")
        self.commit8 = os.environ.get("RACE_COMMIT8", "").strip().lower()
        if len(self.commit8) != 8 or any(c not in "0123456789abcdef" for c in self.commit8):
            raise RuntimeError("RACE_COMMIT8 harus 8 karakter hex commit submit")
        self.state = State(os.environ.get("STATE_FILE", "").strip() or "bot-state.json")
        self.kering = os.environ.get("BOT_DRY_RUN", "") == "1"
        self.cache_harga: dict[str, tuple[float, list[tuple[int, float]]]] = {}

    # -- pembacaan akun --
    def baca_akun(self) -> tuple[float, dict[str, tuple[float, str]]]:
        akun = ambil_json(f"{self.basis}/v1/account", self.kunci)
        equity = float(akun.get("equity") or 0.0)
        if not math.isfinite(equity) or equity <= 0:
            raise RuntimeError("equity akun tidak tersedia / tidak positif")
        posisi: dict[str, tuple[float, str]] = {}
        dokumen = ambil_json(f"{self.basis}/v1/positions", self.kunci)
        for item in dokumen.get("items", []):
            simbol = str(item.get("symbol") or "")
            if simbol:
                posisi[simbol] = (float(item.get("qty") or 0.0), str(item.get("qty") or "0"))
        return equity, posisi

    def baca_instrumen(self) -> dict[str, tuple[float, float]]:
        """simbol -> (min_qty, qty_increment); kosong bila endpoint gagal."""
        try:
            dokumen = ambil_json(f"{self.basis}/v1/instruments?asset_class=fx", self.kunci)
        except Exception:
            return {}
        hasil: dict[str, tuple[float, float]] = {}
        for item in dokumen.get("items", []):
            simbol = str(item.get("symbol") or "")
            if simbol:
                hasil[simbol] = (float(item.get("min_qty") or 0.0),
                                 float(item.get("qty_increment") or 0.0))
        return hasil

    def deret_harga(self, simbol: str, pair: str,
                    segar: dict[str, list[tuple[int, float]]]) -> list[float] | None:
        sekarang = time.time()
        try:
            deret = seri_eur_gbp(segar) if simbol.startswith("EUR-GBP") else candle_kraken(pair)
            self.cache_harga[simbol] = (sekarang, deret)
            segar[simbol] = deret
        except Exception as galat:
            lama = self.cache_harga.get(simbol)
            if lama and sekarang - lama[0] < 2 * 3600:
                deret = lama[1]
            else:
                cap(datetime.now(timezone.utc), f"{simbol} harga gagal, dilewati: {galat}")
                return None
        return [c for _, c in deret]

    # -- pengiriman order --
    def kirim_order(self, simbol: str, sisi: str, qty_teks: str, waktu: datetime) -> bool:
        # Jaga terakhir sebelum seq terpakai: qty harus angka positif yang sah.
        try:
            qty_nilai = float(qty_teks)
        except ValueError:
            cap(waktu, f"{simbol} qty tidak sah ({qty_teks!r}), order dibatalkan")
            return False
        if not math.isfinite(qty_nilai) or qty_nilai <= 0:
            cap(waktu, f"{simbol} qty tidak positif ({qty_teks}), order dibatalkan")
            return False
        self.state.seq += 1
        seq = self.state.seq
        self.state.simpan()  # seq terkunci di disk sebelum order berangkat
        id_klien = f"mf1.{self.commit8}.{seq}"
        if self.kering:
            cap(waktu, f"[kering] {sisi} {qty_teks} {simbol} id={id_klien}")
            self.state.terakhir_ok[simbol] = time.time()
            return True
        muatan = {
            "client_order_id": id_klien,
            "symbol": simbol,
            "asset_class": "fx",
            "side": sisi,
            "type": "market",
            "qty": qty_teks,
            "time_in_force": "gtc",
        }
        try:
            jawaban = ambil_json(f"{self.basis}/v1/orders", self.kunci, muatan)
        except Exception as galat:
            self.state.terakhir_gagal[simbol] = time.time()
            cap(waktu, f"{simbol} order ditolak: {galat}")
            return False
        order = jawaban.get("order") if isinstance(jawaban.get("order"), dict) else {}
        self.state.terakhir_ok[simbol] = time.time()
        self.state.fills_seen += 1
        cap(waktu, f"{sisi} {qty_teks} {simbol} id={id_klien} status={order.get('status', 'diterima')}")
        return True

    # -- satu siklus --
    def siklus(self) -> None:
        waktu = datetime.now(timezone.utc)
        equity, posisi = self.baca_akun()
        instrumen = self.baca_instrumen()
        hari_ini = waktu.strftime("%Y-%m-%d")

        # Peak equity harian + guard drawdown.
        if self.state.hari_peak != hari_ini:
            self.state.hari_peak = hari_ini
            self.state.peak_equity = equity
        self.state.peak_equity = max(self.state.peak_equity, equity)
        if (self.state.hari_jeda != hari_ini and self.state.peak_equity > 0
                and equity <= self.state.peak_equity * (1.0 - DRAWDOWN_HARIAN)):
            self.state.hari_jeda = hari_ini
            cap(waktu, f"guard drawdown: equity {equity:.2f} vs peak "
                       f"{self.state.peak_equity:.2f} -> flatten + jeda hari ini")
        wajib_flat = (self.state.hari_jeda == hari_ini
                      or any(mulai <= waktu < selesai for mulai, selesai in JENDELA_FLAT))

        # Harga + target mentah tiap pasangan.
        segar: dict[str, list[tuple[int, float]]] = {}
        harga: dict[str, float] = {}
        target: dict[str, float] = {}
        for simbol, pair in PASANGAN:
            closes = self.deret_harga(simbol, pair, segar)
            if closes is None:
                continue
            harga[simbol] = closes[-1]
            target[simbol] = 0.0 if wajib_flat else fraksi_target(closes)
            if instrumen and simbol not in instrumen:
                target[simbol] = 0.0  # pasangan keluar daftar: hanya boleh menutup

        # Batas gross: kecilkan semua target sebanding bila melebihi.
        gross = sum(abs(v) for v in target.values())
        if gross > GROSS_MAKS:
            for simbol in target:
                target[simbol] *= GROSS_MAKS / gross

        ringkas = []
        for simbol, _pair in PASANGAN:
            qty, qty_teks = posisi.get(simbol, (0.0, "0"))
            if simbol not in harga:
                ringkas.append(f"{simbol.split('.')[0]}:tanpa-harga")
                continue
            try:
                satuan = nilai_satuan_usd(simbol, harga[simbol], harga.get("GBP-USD.MASSIVE_FX"))
            except RuntimeError as galat:
                cap(waktu, str(galat))
                continue
            nilai_pegang = qty * satuan
            nilai_target = target[simbol] * equity
            ringkas.append(f"{simbol.split('.')[0]} t{target[simbol] * 100:+.1f}%"
                           f"/p{nilai_pegang / equity * 100:+.1f}%")
            selisih = nilai_target - nilai_pegang
            if abs(selisih) < BAND_REBALANCE * equity:
                continue
            sekarang = time.time()
            if sekarang - self.state.terakhir_gagal.get(simbol, 0.0) < COOLDOWN_GAGAL_DETIK:
                continue
            membangun_dari_nol = abs(nilai_pegang) < 0.001 * equity
            if (not wajib_flat and not membangun_dari_nol
                    and sekarang - self.state.terakhir_ok.get(simbol, 0.0) < COOLDOWN_OK_DETIK):
                continue
            irisan = max(-IRISAN_ORDER_MAKS * equity,
                         min(IRISAN_ORDER_MAKS * equity, selisih))
            sisi = "buy" if irisan > 0 else "sell"
            menutup_penuh = target[simbol] == 0.0 and abs(selisih) <= IRISAN_ORDER_MAKS * equity
            if menutup_penuh and qty != 0.0:
                qty_order = qty_teks.lstrip("-")
            else:
                mentah = abs(irisan) / satuan
                _min_qty, langkah = instrumen.get(simbol, (0.0, 0.0))
                if langkah > 0:
                    mentah = math.floor(mentah / langkah + 1e-9) * langkah
                    desimal = max(0, min(8, -math.floor(math.log10(langkah)))) if langkah < 1 else 0
                else:
                    mentah = math.floor(mentah * 100.0) / 100.0
                    desimal = 2
                if mentah <= 0 or (instrumen.get(simbol, (0.0, 0.0))[0] > mentah > 0
                                   and not menutup_penuh):
                    continue
                qty_order = f"{mentah:.{desimal}f}"
            self.kirim_order(simbol, sisi, qty_order, waktu)

        cap(waktu, f"siklus equity={equity:.2f} flat={wajib_flat} "
                   f"fills_seen={self.state.fills_seen} " + " ".join(ringkas))
        self.state.simpan()

    def jalan(self) -> int:
        jeda = max(30, int(os.environ.get("POLL_INTERVAL_SEC", str(JEDA_SIKLUS_DETIK))))
        sekali = os.environ.get("ONCE", "") == "1"
        cap(datetime.now(timezone.utc),
            f"Senja Forex Carry mulai commit8={self.commit8} kering={self.kering} "
            f"seq_awal={self.state.seq} pasangan={len(PASANGAN)}")
        while True:
            try:
                self.siklus()
            except Exception as galat:  # jaringan/API: catat, lanjut siklus berikut
                cap(datetime.now(timezone.utc), f"siklus gagal: {galat}")
                try:
                    self.state.simpan()
                except OSError:
                    pass
            if sekali:
                return 0
            time.sleep(jeda)


def main() -> int:
    try:
        return Bot().jalan()
    except RuntimeError as galat:
        print(f"galat konfigurasi: {galat}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
