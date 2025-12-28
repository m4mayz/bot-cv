import logging
import os
import re
import asyncio
import shutil
import chardet
import threading
from datetime import datetime
from flask import Flask
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, InputMediaDocument
from telegram.constants import ParseMode
from telegram.ext import Application, CommandHandler, MessageHandler, filters, ContextTypes, ConversationHandler, CallbackQueryHandler
from telegram.error import TelegramError, TimedOut, RetryAfter

# Web server untuk keep-alive
app_flask = Flask(__name__)

@app_flask.route('/')
def home():
    return "Bot is running!", 200

@app_flask.route('/health')
def health():
    return "OK", 200

def run_flask():
    port = int(os.environ.get("PORT", 10000))
    app_flask.run(host='0.0.0.0', port=port)

# Konfigurasi logging
logging.basicConfig(format='%(asctime)s - %(name)s - %(levelname)s - %(message)s', level=logging.INFO)
logger = logging.getLogger(__name__)

# ID pengguna yang diizinkan (ganti dengan ID pengguna yang sebenarnya)
ALLOWED_USERID = [1796144540]

# Status percakapan
MEMILIH_MODE, MENUNGGU_FILE, INPUT_ADMIN_NAVY, MENUNGGU_INPUT, MEMPROSES_FILE, MENUNGGU_VCF = range(6)

# Konstanta mode
TXT_KE_VCF = 'TXT_KE_VCF'
PECAH_TXT_KE_VCF = 'PECAH_TXT_KE_VCF'
VCF_KE_TXT = 'VCF_KE_TXT'
CV_ADMIN_NAVY = 'CV_ADMIN_NAVY'

MAX_RETRIES = 3
RETRY_DELAY = 5
BATCH_SIZE = 10  # Reduced batch size for better reliability
DELAY_BETWEEN_BATCHES = 1  # Increased delay between batches

# Fungsi pembantu
def clear_nonDigit(ctc):
    # Hapus semua karakter non-digit
    clean_number = re.sub(r'\D', '', ctc)
    return clean_number

def is_validNumber(ctc):
    # Hapus '+' di awal untuk pengecekan panjang
    clean_number = ctc.lstrip('+')

    # Cek apakah nomor terdiri dari 10-20 digit
    if re.match(r'^\d{10,20}$', clean_number):
        return True
    return False

def generate_VCF(ctc, name_ctc, nomor_awal=1):
    konten = ''
    for i, nomor in enumerate(ctc, start=nomor_awal):
        konten += f"BEGIN:VCARD\nVERSION:3.0\nFN:{name_ctc} {str(i).zfill(3)}\n"
        konten += f"TEL;TYPE=CELL:+{clear_nonDigit(nomor)}\nEND:VCARD\n\n"
    return konten

def split_VCF(konten_vcf, max_ctc):
    kontak = konten_vcf.split('BEGIN:VCARD')[1:]  # Memecah konten VCF menjadi kontak individu
    vcf_terpecah = []
    vcf_saat_ini = ''
    jumlah_kontak = 0

    for kontak in kontak:
        if jumlah_kontak >= max_ctc:
            vcf_terpecah.append(vcf_saat_ini)
            vcf_saat_ini = ''
            jumlah_kontak = 0
        vcf_saat_ini += 'BEGIN:VCARD' + kontak
        jumlah_kontak += 1

    if vcf_saat_ini:
        vcf_terpecah.append(vcf_saat_ini)

    return vcf_terpecah

def extractinfo_TXT(path_file):
    ctcAdmin = []
    ctcNavy = []
    link_whatsapp = None
    nama_grup = None
    deskripsi_grup = None

    # Definisikan kata kunci
    admin_keywords = ['管理', '管理号', '管理员', '社群管理员', '群管理', 'manage', '（管理员）']
    navy_keywords = ['水军', '水军号', 'navy', '（海军）']
    group_name_keywords = ['群名', '群名称', '小群群名', '社群名称']
    description_keywords = ['公告', '群描述', '群介绍']

    # Tambahkan variasi dengan titik dua
    admin_keywords_with_colon = admin_keywords + [kw + '：' for kw in admin_keywords] + [kw + ':' for kw in admin_keywords]
    navy_keywords_with_colon = navy_keywords + [kw + '：' for kw in navy_keywords] + [kw + ':' for kw in navy_keywords]
    group_name_keywords_with_colon = group_name_keywords + [kw + '：' for kw in group_name_keywords] + [kw + ':' for kw in group_name_keywords]
    description_keywords_with_colon = description_keywords + [kw + '：' for kw in description_keywords] + [kw + ':' for kw in description_keywords]

    all_keywords = admin_keywords_with_colon + navy_keywords_with_colon + group_name_keywords_with_colon + description_keywords_with_colon

    def is_keyword_line(line, keywords):
        line = line.strip().lower()
        return any(line.startswith(keyword.lower()) for keyword in keywords)

    current_section = None
    group_name_found = False
    description_found = False

    with open(path_file, 'rb') as file:
        raw_data = file.read()
        result = chardet.detect(raw_data)
        encoding = result['encoding']

    with open(path_file, 'r', encoding=encoding) as file:
        lines = file.readlines()
        total_lines = len(lines)
        i = 0

        while i < total_lines:
            line = lines[i].strip()

            if not line:
                i += 1
                continue

            # Cek link WhatsApp
            if not link_whatsapp:
                link_whatsapp_match = re.search(r'(https://chat\.whatsapp\.com/\S+)', line)
                if link_whatsapp_match:
                    link_whatsapp = link_whatsapp_match.group(1)

            # Cek nama grup
            if not group_name_found and is_keyword_line(line, group_name_keywords_with_colon):
                group_name_found = True
                nama_grup = ""
                i += 1
                while i < total_lines and lines[i].strip() and not is_keyword_line(lines[i], all_keywords):
                    nama_grup += lines[i].strip() + " "
                    i += 1
                nama_grup = nama_grup.strip()
                continue

            # Cek deskripsi grup
            if not description_found and is_keyword_line(line, description_keywords_with_colon):
                description_found = True
                deskripsi_grup = ""
                i += 1
                while i < total_lines and lines[i].strip() and not is_keyword_line(lines[i], all_keywords):
                    deskripsi_grup += lines[i].strip() + "\n"
                    i += 1
                deskripsi_grup = deskripsi_grup.strip()
                continue

            # Deteksi bagian dan ekstrak nomor
            if is_keyword_line(line, admin_keywords_with_colon):
                current_section = 'admin'
                i += 1
                while i < total_lines and not lines[i].strip():
                    i += 1
                while i < total_lines:
                    clean_number = clear_nonDigit(lines[i].strip())
                    if is_validNumber(clean_number):
                        ctcAdmin.append(clean_number)
                        i += 1
                    elif not lines[i].strip():
                        i += 1
                    else:
                        break
                continue
            elif is_keyword_line(line, navy_keywords_with_colon):
                current_section = 'navy'
                i += 1
                while i < total_lines and not lines[i].strip():
                    i += 1
                while i < total_lines:
                    clean_number = clear_nonDigit(lines[i].strip())
                    if is_validNumber(clean_number):
                        ctcNavy.append(clean_number)
                        i += 1
                    elif not lines[i].strip():
                        i += 1
                    else:
                        break
                continue

            i += 1

    return ctcAdmin, ctcNavy, link_whatsapp, nama_grup, deskripsi_grup

def extract_vcf_info(vcf_content):
    # Regex pattern to match phone numbers in VCF format
    pattern = r'TEL.*?:(.*)'
    numbers = re.findall(pattern, vcf_content)

    # Filter only digits from each number
    return [''.join(char for char in num if char.isdigit()) for num in numbers]

def encode_filename_for_telegram(filename):
    # Encode emoji dan karakter khusus menjadi format yang aman untuk Windows
    safe_chars = 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_. '
    encoded = ''
    
    for char in filename:
        if char in safe_chars:
            encoded += char
        else:
            # Convert emoji/karakter khusus ke format hex
            encoded += f'[{ord(char):04X}]'
    
    return encoded

# Pengendali perintah
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    id_pengguna = update.effective_user.id
    if id_pengguna not in ALLOWED_USERID:
        await update.message.reply_text("<i>Anda tidak memiliki akses ke bot ini. Beli akses bot pm: @m4mayz.</i>", parse_mode=ParseMode.HTML)
        return ConversationHandler.END

    context.user_data.clear()  # Membersihkan data yang ada

    perintah = [
        ("/start", "Memulai bot dan pilih mode."),
        ("/cancel", "Ketik kapan saja utk membatalkan dan mereset semua operasi yang berjalan."),
        ("/help", "Bantuan cara menggunakan bot.")
    ]

    daftar_perintah = "\n".join([f"{cmd} - {desc}" for cmd, desc in perintah])

    keyboard = [
    [
        InlineKeyboardButton("PECAH TXT ke VCF", callback_data=PECAH_TXT_KE_VCF),
    ],
    [
        InlineKeyboardButton("TXT ke VCF", callback_data=TXT_KE_VCF),
        InlineKeyboardButton("VCF ke TXT", callback_data=VCF_KE_TXT)
    ],
    [
        InlineKeyboardButton("CV ADMIN/NAVY", callback_data=CV_ADMIN_NAVY),
    ]
    ]
    reply_markup = InlineKeyboardMarkup(keyboard)

    await update.message.reply_text(
        f"Daftar Perintah:<blockquote>{daftar_perintah}</blockquote>Pilih mode dengan memilih salah satu tombol berikut:",
        reply_markup=reply_markup,
        parse_mode=ParseMode.HTML
    )

    return MEMILIH_MODE

async def pilih_mode(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()

    mode = query.data
    context.user_data['mode'] = mode
    context.user_data['file'] = []

    # Bersihkan folder pengguna
    id_pengguna = update.effective_user.id
    folder_pengguna = f"file_pengguna_{id_pengguna}"
    if os.path.exists(folder_pengguna):
        shutil.rmtree(folder_pengguna)
    os.makedirs(folder_pengguna, exist_ok=True)

    if mode == TXT_KE_VCF:
        await query.message.reply_text("<blockquote>Kirim satu atau banyak file TXT.</blockquote>", parse_mode=ParseMode.HTML)
        return MENUNGGU_FILE
    elif mode == PECAH_TXT_KE_VCF:
        await query.message.reply_text("<blockquote>Kirim satu file TXT. (HARUS SATU)</blockquote>", parse_mode=ParseMode.HTML)
        return MENUNGGU_FILE
    elif mode == VCF_KE_TXT:
        await query.message.reply_text("<blockquote>Kirim satu atau banyak file VCF.</blockquote>", parse_mode=ParseMode.HTML)
        return MENUNGGU_VCF
    elif mode == CV_ADMIN_NAVY:
        await query.message.reply_text(
            "Masukkan nomor admin atau navy tambahan dengan format berikut:<blockquote>"
            "ADM\n(daftar nomor admin)\n\nNAV\n(daftar nomor navy)</blockquote>"
            "Biarin kosong aja kalo gaada. Ketik /selesai kalo udah.",
            parse_mode=ParseMode.HTML
        )
        return INPUT_ADMIN_NAVY
    else:
        await query.message.reply_text("<blockquote>Mode yang dipilih tidak valid.</blockquote> Silakan mulai lagi dengan /start", parse_mode=ParseMode.HTML)
        return ConversationHandler.END

async def tangani_file(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    id_pengguna = update.effective_user.id
    file = await update.message.document.get_file()
    nama_file = update.message.document.file_name
    ekstensi_file = os.path.splitext(nama_file)[1].lower()

    if ekstensi_file != '.txt':
        await update.message.reply_text("Maaf, hanya file TXT yang didukung. Coba kirim lagi.", parse_mode=ParseMode.HTML)
        return MENUNGGU_FILE

    folder_pengguna = f"file_pengguna_{id_pengguna}"
    os.makedirs(folder_pengguna, exist_ok=True)
    path_file = os.path.join(folder_pengguna, nama_file)
    await file.download_to_drive(path_file)

    context.user_data['file'].append(path_file)

    mode = context.user_data.get('mode')
    if mode == PECAH_TXT_KE_VCF and len(context.user_data['file']) > 1:
        await update.message.reply_text("<blockquote>Hanya satu file yang diizinkan dalam mode TXT ke VCF.</blockquote>Silakan mulai lagi dengan /start", parse_mode=ParseMode.HTML)
        return ConversationHandler.END

    if mode == TXT_KE_VCF:
        await update.message.reply_text(f"<blockquote>File {nama_file} diterima.</blockquote>Kirim file lain atau ketik /selesai.", parse_mode=ParseMode.HTML)
        return MENUNGGU_FILE
    elif mode == PECAH_TXT_KE_VCF:
        return await proses_admin_navy(update, context)

async def tangani_vcf(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    id_pengguna = update.effective_user.id
    file = await update.message.document.get_file()
    nama_file = update.message.document.file_name
    ekstensi_file = os.path.splitext(nama_file)[1].lower()

    if ekstensi_file != '.vcf':
        await update.message.reply_text("Maaf, hanya file VCF yang didukung. Coba kirim lagi", parse_mode=ParseMode.HTML)
        return MENUNGGU_VCF

    folder_pengguna = f"file_pengguna_{id_pengguna}"
    os.makedirs(folder_pengguna, exist_ok=True)
    path_file = os.path.join(folder_pengguna, nama_file)
    await file.download_to_drive(path_file)

    context.user_data['file'].append(path_file)

    await update.message.reply_text(f"<blockquote>File {nama_file} diterima.</blockquote>Kirim file VCF lain atau ketik /selesai untuk mulai CV VCF ke TXT.", parse_mode=ParseMode.HTML)
    return MENUNGGU_VCF

async def selesai_mengirim_file(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not context.user_data.get('file'):
        await update.message.reply_text("<blockquote>Tidak ada file yang dikirim. Silakan kirim setidaknya satu file.</blockquote>", parse_mode=ParseMode.HTML)
        return MENUNGGU_FILE

    mode = context.user_data.get('mode')
    if mode == VCF_KE_TXT:
        await update.message.reply_text("<blockquote>Memproses file...</blockquote>", parse_mode=ParseMode.HTML)
        return await proses_vcf_ke_txt(update, context)
    else:
        return await proses_admin_navy(update, context)

async def proses_vcf_ke_txt(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        id_pengguna = update.effective_user.id
        folder_pengguna = f"file_pengguna_{id_pengguna}"
        semua_file_txt = []

        for path_file_vcf in context.user_data['file']:
            with open(path_file_vcf, 'rb') as file:
                raw_data = file.read()
                result = chardet.detect(raw_data)
                encoding = result['encoding']

            with open(path_file_vcf, 'r', encoding=encoding) as file:
                vcf_content = file.read()

            contacts = extract_vcf_info(vcf_content)
            txt_content = "\n".join(contacts)

            nama_file_txt = os.path.splitext(os.path.basename(path_file_vcf))[0] + ".txt"
            path_file_txt = os.path.join(folder_pengguna, nama_file_txt)

            with open(path_file_txt, 'w', encoding='utf-8') as file:
                file.write(txt_content)

            semua_file_txt.append(path_file_txt)

        # Kirim file TXT dalam batch
        for i in range(0, len(semua_file_txt), 10):
            batch = semua_file_txt[i:i+10]
            await asyncio.sleep(5)
            await kirim_album_txt(update, batch)

            current_files_sent = min((i + 10), len(semua_file_txt))
            await update.message.reply_text(f"<blockquote>{current_files_sent} dari {len(semua_file_txt)} file telah dikirim...</blockquote>", parse_mode=ParseMode.HTML)

            # Tambahkan jeda 3 detik antara batch
            if i + 10 < len(semua_file_txt):
                await asyncio.sleep(1)

        await update.message.reply_text(f"<blockquote>Semua file VCF telah di CV ke TXT dan dikirim.</blockquote>Ketik /cancel untuk kembali ke menu utama atau kirim file VCF lain untuk di CV.", parse_mode=ParseMode.HTML)

        # Bersihkan file-file setelah dikirim
        for path_file in context.user_data['file'] + semua_file_txt:
            os.remove(path_file)
        context.user_data['file'] = []

        return MENUNGGU_VCF

    except Exception as e:
        logger.error(f"Kesalahan dalam proses_vcf_ke_txt: {str(e)}")
        await update.message.reply_text("<blockquote>Terjadi kesalahan saat memproses file. Silakan mulai lagi dengan /start</blockquote>", parse_mode=ParseMode.HTML)
        return ConversationHandler.END

async def kirim_album_txt(update: Update, file_txt):
    for attempt in range(MAX_RETRIES):
        try:
            grup_media = []
            for path_file_txt in file_txt:
                with open(path_file_txt, 'rb') as file:
                    grup_media.append(InputMediaDocument(media=file))

            try:
                await update.message.reply_media_group(media=grup_media)
                break
            except RetryAfter as e:
                wait_time = e.retry_after + 1
                await asyncio.sleep(wait_time)
                continue
            except TimedOut:
                await asyncio.sleep(RETRY_DELAY * (attempt + 1))
                continue

        except TelegramError as e:
            logger.error(f"Telegram error in kirim_album_txt (attempt {attempt + 1}): {str(e)}")
            if attempt == MAX_RETRIES - 1:
                await update.message.reply_text(
                    "<blockquote>Terjadi kesalahan saat mengirim file TXT. "
                    "Mencoba mengirim satu per satu...</blockquote>",
                    parse_mode=ParseMode.HTML
                )
                # Fallback to sending files individually
                for path_file_txt in file_txt:
                    try:
                        with open(path_file_txt, 'rb') as file:
                            await update.message.reply_document(document=file)
                        await asyncio.sleep(1)
                    except Exception as e:
                        logger.error(f"Error sending individual file: {str(e)}")
                        continue

async def proses_admin_navy(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    mode = context.user_data.get('mode')
    ctcAdmin = set()
    ctcNavy = set()

    for path_file in context.user_data['file']:
        file_kontak_admin, file_kontak_navy, link_whatsapp, nama_grup, deskripsi_grup = extractinfo_TXT(path_file)
        ctcAdmin.update(file_kontak_admin)
        ctcNavy.update(file_kontak_navy)

        if link_whatsapp:
            await update.message.reply_text(f"<i>Link:</i>", parse_mode=ParseMode.HTML)
            await update.message.reply_text(f"{link_whatsapp}", parse_mode=ParseMode.HTML)
        if nama_grup:
            await update.message.reply_text(f"<i>Nama grup:</i>", parse_mode=ParseMode.HTML)
            await update.message.reply_text(f"{nama_grup}", parse_mode=ParseMode.HTML)
        if deskripsi_grup:
            await update.message.reply_text(f"<i>Deskripsi grup:</i>", parse_mode=ParseMode.HTML)
            await update.message.reply_text(f"{deskripsi_grup}", parse_mode=ParseMode.HTML)

    if ctcAdmin and ctcNavy:
        await update.message.reply_text(
            "Admin & Navy Terdeteksi: <blockquote>ADM\n" + '\n'.join(ctcAdmin) + "\n\nNAV\n" + '\n'.join(ctcNavy) + "</blockquote>",
            parse_mode=ParseMode.HTML
        )
    elif ctcAdmin:
        await update.message.reply_text(
            "Admin Terdeteksi: <blockquote>ADM\n" + '\n'.join(ctcAdmin) + "</blockquote>",
            parse_mode=ParseMode.HTML
        )
    elif ctcNavy:
        await update.message.reply_text(
            "Navy Terdeteksi: <blockquote>NAV\n" + '\n'.join(ctcNavy) + "</blockquote>",
            parse_mode=ParseMode.HTML
        )

    context.user_data['ctcAdmin'] = list(ctcAdmin)
    context.user_data['ctcNavy'] = list(ctcNavy)

    await update.message.reply_text(
        "Masukkan nomor admin atau navy tambahan dengan format berikut:<blockquote>"
        "ADM\n(daftar nomor admin)\n\nNAV\n(daftar nomor navy)</blockquote>"
        "Biarin kosong aja kalo gaada. Ketik /selesai kalo udah.",
        parse_mode=ParseMode.HTML
    )
    return INPUT_ADMIN_NAVY

async def tangani_input_admin_navy(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if update.message.text.lower() == '/selesai':
        return await finalisasi_admin_navy(update, context)

    if 'input_admin_navy' not in context.user_data:
        context.user_data['input_admin_navy'] = update.message.text
    else:
        context.user_data['input_admin_navy'] += '\n' + update.message.text

    await update.message.reply_text("<blockquote>Input diterima.</blockquote> Ketik /selesai", parse_mode=ParseMode.HTML)
    return INPUT_ADMIN_NAVY

async def finalisasi_admin_navy(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    teks_input = context.user_data.get('input_admin_navy', '')
    ctcAdmin = context.user_data.get('ctcAdmin', [])
    ctcNavy = context.user_data.get('ctcNavy', [])
    grup_saat_ini = None

    for baris in teks_input.split('\n'):
        baris = baris.strip()
        if baris == 'ADM':
            grup_saat_ini = ctcAdmin
        elif baris == 'NAV':
            grup_saat_ini = ctcNavy
        elif grup_saat_ini is not None and baris:
            grup_saat_ini.append(clear_nonDigit(baris))

    context.user_data['ctcAdmin'] = ctcAdmin
    context.user_data['ctcNavy'] = ctcNavy

    if not context.user_data.get('mode') == CV_ADMIN_NAVY:
        await update.message.reply_text(
            "Masukkan keterangan dengan urutan seperti berikut:\n"
            "<blockquote>Nama ctc\nNama file (kasih - kalo mau nama file cuman angka)\nNomor awal file\nJumlah ctc per file (kalo pilih mode pecah txt doang)</blockquote>\n"
            "Contoh (Mode PECAH TXT ke VCF):\n<blockquote>CLIENT\nNIKE-\n10\n100</blockquote>\n"
            "Contoh (Mode TXT ke VCF):\n<blockquote>CLIENT\n-\n90</blockquote>",
            parse_mode=ParseMode.HTML
        )
        return MENUNGGU_INPUT
    else:
        if ctcAdmin and ctcNavy:
            nama_file_admin_navy = f"ADMIN NAVY.vcf"
            nama_kontak_admin = f"1-ADMIN"
            nama_kontak_navy = f"1-NAVY"
            admin_vcf = generate_VCF(ctcAdmin, nama_kontak_admin)
            navy_vcf = generate_VCF(ctcNavy, nama_kontak_navy)
            vcf_gabungan = admin_vcf + navy_vcf
            await kirim_vcf(update, vcf_gabungan, nama_file_admin_navy)
        elif ctcAdmin:
            nama_file_admin = f"ADMIN.vcf"
            nama_kontak_admin = f"1-ADMIN"
            admin_vcf = generate_VCF(ctcAdmin, nama_kontak_admin)
            await kirim_vcf(update, admin_vcf, nama_file_admin)
        elif ctcNavy:
            nama_file_navy = f"NAVY.vcf"
            nama_kontak_navy = f"1-NAVY"
            navy_vcf = generate_VCF(ctcNavy, nama_kontak_navy)
            await kirim_vcf(update, navy_vcf, nama_file_navy)

        await update.message.reply_text(f"<blockquote>Semua file telah diproses dan dikirim sebagai VCF.</blockquote>Kirim /start untuk memulai lagi.", parse_mode=ParseMode.HTML)
        return ConversationHandler.END

async def tangani_input(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    input_user = update.message.text.split('\n')
    if len(input_user) < 3 or (context.user_data['mode'] == PECAH_TXT_KE_VCF and len(input_user) < 4):
        await update.message.reply_text("<blockquote>Input tidak lengkap. Mohon masukkan semua keterangan yang diminta.</blockquote>", parse_mode=ParseMode.HTML)
        return MENUNGGU_INPUT

    context.user_data['nama_ctc'] = input_user[0].strip()
    try:
        context.user_data['nomor_awal_file'] = int(input_user[2].strip())
    except ValueError:
        await update.message.reply_text("<blockquote>Nomor awal file harus berupa angka. Coba lagi.</blockquote>", parse_mode=ParseMode.HTML)
        return MENUNGGU_INPUT

    context.user_data['nama_file'] = '' if input_user[1].strip() == '-' else input_user[1].strip()

    if context.user_data['mode'] == PECAH_TXT_KE_VCF:
        try:
            context.user_data['max_ctc'] = int(input_user[3].strip())
        except ValueError:
            await update.message.reply_text("<blockquote>Jumlah CTC per file harus berupa angka. Coba lagi.</blockquote>", parse_mode=ParseMode.HTML)
            return MENUNGGU_INPUT

    await update.message.reply_text("<blockquote>Memproses file...</blockquote>", parse_mode=ParseMode.HTML)
    return await proses_file(update, context)

async def proses_file(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        ctcAdmin = context.user_data['ctcAdmin']
        ctcNavy = context.user_data['ctcNavy']
        kontak_dikeluarkan = set(ctcAdmin + ctcNavy)
        nomor_saat_ini_kontak = 1  # Nomor awal untuk kontak
        nomor_awal = context.user_data['nomor_awal_file']
        nomor_saat_ini_file = context.user_data['nomor_awal_file']  # Nomor awal untuk file
        nama_ctc = context.user_data['nama_ctc']
        mode = context.user_data['mode']

        semua_file_vcf = []
        id_pengguna = update.effective_user.id
        folder_pengguna = f"file_pengguna_{id_pengguna}"

        for path_file in context.user_data['file']:
            kontak = []

            # Baca kontak dari file
            with open(path_file, 'rb') as file:
                raw_data = file.read()
                result = chardet.detect(raw_data)
                encoding = result['encoding']

            with open(path_file, 'r', encoding=encoding) as file:
                for baris in file:
                    nomor_bersih = clear_nonDigit(baris.strip())
                    if is_validNumber(nomor_bersih) and nomor_bersih not in kontak_dikeluarkan:
                        kontak.append(nomor_bersih)

            # Generate konten VCF
            konten_vcf = generate_VCF(kontak, nama_ctc, nomor_saat_ini_kontak)

            # Tangani mode PECAH_TXT_KE_VCF
            if mode == PECAH_TXT_KE_VCF:
                max_ctc = context.user_data['max_ctc']
                vcf_terpecah = split_VCF(konten_vcf, max_ctc)
                for i, vcf_pecahan in enumerate(vcf_terpecah):
                    prefiks_nama_file = context.user_data.get('nama_file', '')
                    prefiks_nama_file = encode_filename_for_telegram(prefiks_nama_file) if prefiks_nama_file else ''
                    nama_file_vcf = f"{prefiks_nama_file}{nomor_saat_ini_file}.vcf" if prefiks_nama_file else f"{nomor_saat_ini_file}.vcf"
                    path_file_vcf = os.path.join(folder_pengguna, nama_file_vcf)
                    semua_file_vcf.append((path_file_vcf, vcf_pecahan))
                    nomor_saat_ini_file += 1
            else:
                prefiks_nama_file = context.user_data.get('nama_file', '')
                prefiks_nama_file = encode_filename_for_telegram(prefiks_nama_file) if prefiks_nama_file else ''
                nama_file_vcf = f"{prefiks_nama_file}{nomor_saat_ini_file}.vcf" if prefiks_nama_file else f"{nomor_saat_ini_file}.vcf" if prefiks_nama_file else f"{nomor_saat_ini_file}.vcf"
                path_file_vcf = os.path.join(folder_pengguna, nama_file_vcf)
                semua_file_vcf.append((path_file_vcf, konten_vcf))
                nomor_saat_ini_file += 1

            os.remove(path_file)
            nomor_saat_ini_kontak += len(kontak)

        # Kirim file VCF dalam batch
        for i in range(0, len(semua_file_vcf), BATCH_SIZE):
            batch = semua_file_vcf[i:i+BATCH_SIZE]
            await asyncio.sleep(5)
            await kirim_album_vcf(update, batch)

            current_files_sent = min((i + BATCH_SIZE), len(semua_file_vcf))
            await update.message.reply_text(
                f"<blockquote>{current_files_sent} dari {len(semua_file_vcf)} file telah dikirim...</blockquote>",
                parse_mode=ParseMode.HTML
            )

            if i + BATCH_SIZE < len(semua_file_vcf):
                await asyncio.sleep(1)

        # Proses dan kirim file VCF untuk admin/navy
        nama_file_awal = os.path.splitext(os.path.basename(semua_file_vcf[0][0]))[0]
        nama_file_akhir = os.path.splitext(os.path.basename(semua_file_vcf[-1][0]))[0]

        hari = datetime.now().day
        bln = datetime.now().month
        tgl = f"{hari}/{bln}"
        
        if nama_file_awal == nama_file_akhir:
            if ctcAdmin and ctcNavy:
                nama_file_admin_navy = f"{nama_file_awal} ADMIN NAVY.vcf"
                nama_kontak_admin = f"{tgl} ADMIN {prefiks_nama_file}{nomor_awal}-{nomor_awal+len(semua_file_vcf)-1}"
                nama_kontak_navy = f"{tgl} NAVY {prefiks_nama_file}{nomor_awal}-{nomor_awal+len(semua_file_vcf)-1}"
                admin_vcf = generate_VCF(ctcAdmin, nama_kontak_admin)
                navy_vcf = generate_VCF(ctcNavy, nama_kontak_navy)
                vcf_gabungan = admin_vcf + navy_vcf
                await kirim_vcf(update, vcf_gabungan, nama_file_admin_navy)
            elif ctcAdmin:
                nama_file_admin = f"{nama_file_awal} ADMIN.vcf"
                nama_kontak_admin = f"{tgl} ADMIN {prefiks_nama_file}{nomor_awal}-{nomor_awal+len(semua_file_vcf)-1}"
                admin_vcf = generate_VCF(ctcAdmin, nama_kontak_admin)
                await kirim_vcf(update, admin_vcf, nama_file_admin)
            elif ctcNavy:
                nama_file_navy = f"{nama_file_awal} NAVY.vcf"
                nama_kontak_navy = f"{tgl} NAVY {prefiks_nama_file}{nomor_awal}-{nomor_awal+len(semua_file_vcf)-1}"
                navy_vcf = generate_VCF(ctcNavy, nama_kontak_navy)
                await kirim_vcf(update, navy_vcf, nama_file_navy)
        else:
            if ctcAdmin and ctcNavy:
                nama_file_admin_navy = f"{nama_file_awal}-{nama_file_akhir} ADMIN NAVY.vcf" if len(prefiks_nama_file) <= 3 else f"{prefiks_nama_file}{nomor_awal}-{nomor_awal+len(semua_file_vcf)-1} ADMIN-NAVY.vcf"
                nama_kontak_admin = f"{tgl} ADMIN {prefiks_nama_file}{nomor_awal}-{nomor_awal+len(semua_file_vcf)-1}"
                nama_kontak_navy = f"{tgl} NAVY {prefiks_nama_file}{nomor_awal}-{nomor_awal+len(semua_file_vcf)-1}"
                admin_vcf = generate_VCF(ctcAdmin, nama_kontak_admin)
                navy_vcf = generate_VCF(ctcNavy, nama_kontak_navy)
                vcf_gabungan = admin_vcf + navy_vcf
                await kirim_vcf(update, vcf_gabungan, nama_file_admin_navy)
            elif ctcAdmin:
                nama_file_admin = f"{nama_file_awal}-{nama_file_akhir} ADMIN.vcf" if len(prefiks_nama_file) <= 3 else f"{prefiks_nama_file}{nomor_awal}-{nomor_awal+len(semua_file_vcf)-1} ADMIN.vcf"
                nama_kontak_admin = f"{tgl} ADMIN {prefiks_nama_file}{nomor_awal}-{nomor_awal+len(semua_file_vcf)-1}"
                admin_vcf = generate_VCF(ctcAdmin, nama_kontak_admin)
                await kirim_vcf(update, admin_vcf, nama_file_admin)
            elif ctcNavy:
                nama_file_navy = f"{nama_file_awal}-{nama_file_akhir} NAVY.vcf" if len(prefiks_nama_file) <= 3 else f"{prefiks_nama_file}{nomor_awal}-{nomor_awal+len(semua_file_vcf)-1} NAVY.vcf"
                nama_kontak_navy = f"{tgl} NAVY {prefiks_nama_file}{nomor_awal}-{nomor_awal+len(semua_file_vcf)-1}"
                navy_vcf = generate_VCF(ctcNavy, nama_kontak_navy)
                await kirim_vcf(update, navy_vcf, nama_file_navy)

        await update.message.reply_text(f"<blockquote>Semua file telah diproses dan dikirim sebagai VCF.</blockquote>Kirim /start untuk memulai lagi.", parse_mode=ParseMode.HTML)
        context.user_data['file'] = []  # Bersihkan daftar file
        return ConversationHandler.END

    except Exception as e:
        logger.error(f"Kesalahan dalam proses_file: {str(e)}")
        await update.message.reply_text("<blockquote>Terjadi kesalahan saat memproses file. Silakan mulai lagi dengan /start</blockquote>", parse_mode=ParseMode.HTML)
        return ConversationHandler.END

async def kirim_album_vcf(update: Update, file_vcf):
    for attempt in range(MAX_RETRIES):
        try:
            grup_media = []
            temp_files = []

            # Create all files first
            for path_file_vcf, konten_vcf in file_vcf:
                with open(path_file_vcf, 'w', encoding='utf-8') as file:
                    file.write(konten_vcf)
                temp_files.append(path_file_vcf)
                with open(path_file_vcf, 'rb') as file:
                    grup_media.append(InputMediaDocument(media=file))

            # Send media group with exponential backoff
            try:
                await update.message.reply_media_group(media=grup_media)
                break  # If successful, break the retry loop
            except RetryAfter as e:
                # If we hit rate limits, wait the requested time plus a small buffer
                wait_time = e.retry_after + 1
                await asyncio.sleep(wait_time)
                continue
            except TimedOut:
                # On timeout, wait longer before retrying
                await asyncio.sleep(RETRY_DELAY * (attempt + 1))
                continue

        except TelegramError as e:
            logger.error(f"Telegram error in kirim_album_vcf (attempt {attempt + 1}): {str(e)}")
            if attempt == MAX_RETRIES - 1:  # If this was the last attempt
                await update.message.reply_text(
                    "<blockquote>Terjadi kesalahan saat mengirim file VCF. "
                    "Mencoba mengirim satu per satu...</blockquote>",
                    parse_mode=ParseMode.HTML
                )
                # Fallback to sending files individually
                for path_file_vcf, konten_vcf in file_vcf:
                    try:
                        with open(path_file_vcf, 'w', encoding='utf-8') as file:
                            file.write(konten_vcf)
                        with open(path_file_vcf, 'rb') as file:
                            await update.message.reply_document(document=file)
                        await asyncio.sleep(1)  # Small delay between individual sends
                    except Exception as e:
                        logger.error(f"Error sending individual file: {str(e)}")
                        continue
        finally:
            # Clean up temporary files
            for path_file_vcf in temp_files:
                try:
                    if os.path.exists(path_file_vcf):
                        os.remove(path_file_vcf)
                except Exception as e:
                    logger.error(f"Error removing temporary file: {str(e)}")

async def kirim_vcf(update: Update, konten_vcf: str, nama_file: str):
    with open(nama_file, 'w', encoding='utf-8') as file_vcf:
        file_vcf.write(konten_vcf)
    with open(nama_file, 'rb') as file_vcf:
        await update.message.reply_document(document=file_vcf)
    os.remove(nama_file)

async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    await update.message.reply_text("<blockquote>Operasi dibatalkan.</blockquote>Kirim /start untuk memulai lagi.", parse_mode=ParseMode.HTML)
    return ConversationHandler.END

async def help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    perintah = [
        ("/start", "Memulai bot dan pilih mode."),
        ("/cancel", "Ketik kapan saja utk membatalkan dan mereset semua operasi yang berjalan."),
        ("/help", "Bantuan cara menggunakan bot.")
    ]
    tutorial = [
        ("<b>CARA MENGGUNAKAN BOT CV</b><blockquote>"),
        ("1. Ketik /start kemudian pilih Mode CV."),
        ("2. Kirim data yang akan di CV (TXT)."),
        ("3. Masukkan admin atau navy jika ada. (Input manual)"),
        ("4. Masukkan keterangan CV"),
        ("5. Tunggu proses CV dan selesai.</blockquote>"),
        (" "),
        ("<b>FITUR-FITUR BOT:</b><blockquote>"),
        ("- Support TXT dan VCF"),
        ("- Bot otomatis kirim link WA, deskripsi, nama grup, admin, navy kalo ada."),
        ("- Bisa CV Admin atau Navy terpisah atau otomatis yg sudah ada."),
        ("- Bisa CV sekaligus banyak file, atau CV satu file dipecah."),
        ("- CV fast, gabakal duplikat asal data yg dikirim bener.</blockquote>"),
    ]

    daftar_perintah = "\n".join([f"{cmd} - {desc}" for cmd, desc in perintah])
    tutor = "\n".join([f"{tut}" for tut in tutorial])

    await update.message.reply_text(
        f"{tutor}\n\n{daftar_perintah}\n\nPilih mode dengan /start untuk memulai.",
        parse_mode=ParseMode.HTML
    )

def main():
    # Ambil token dari environment variable
    TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN")
    if not TOKEN:
        raise ValueError("TELEGRAM_BOT_TOKEN environment variable tidak ditemukan!")
    aplikasi = Application.builder().token(TOKEN).build()

    conv_handler = ConversationHandler(
        entry_points=[CommandHandler('start', start)],
        states={
            MEMILIH_MODE: [CallbackQueryHandler(pilih_mode)],
            MENUNGGU_FILE: [
                MessageHandler(filters.Document.ALL, tangani_file),
                CommandHandler('selesai', selesai_mengirim_file)
            ],
            MENUNGGU_VCF: [
                MessageHandler(filters.Document.ALL, tangani_vcf),
                CommandHandler('selesai', selesai_mengirim_file),
                CommandHandler('cancel', cancel)
            ],
            INPUT_ADMIN_NAVY: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, tangani_input_admin_navy),
                CommandHandler('selesai', finalisasi_admin_navy)
            ],
            MENUNGGU_INPUT: [MessageHandler(filters.TEXT & ~filters.COMMAND, tangani_input)]
        },
        fallbacks=[CommandHandler('cancel', cancel)]
    )

    aplikasi.add_handler(conv_handler)
    aplikasi.add_handler(CommandHandler('help', help))

    aplikasi.run_polling(poll_interval=1)

if __name__ == '__main__':
    # Jalankan Flask di thread terpisah untuk keep-alive
    flask_thread = threading.Thread(target=run_flask, daemon=True)
    flask_thread.start()
    
    # Jalankan bot
    main()