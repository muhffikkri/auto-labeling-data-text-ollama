import pandas as pd
import os
import time
from tqdm import tqdm
import glob
import re 
import argparse
import requests
import json

def ollama_generate_stateful(prompt: str, context_in: list = None, model="gemma3:27b", temperature=1.0) -> tuple[str, list]:
    """
    Mengirimkan prompt ke Ollama menggunakan endpoint /api/generate dan mengelola state 'context'.

    Args:
        prompt (str): Teks prompt yang akan dikirim.
        context_in (list, optional): Objek konteks dari respons sebelumnya untuk melanjutkan state.
        model (str, optional): Model yang digunakan.
        temperature (float, optional): Kreativitas model.

    Returns:
        tuple[str, list]: Sebuah tuple berisi (respons teks dari model, objek konteks baru).
    """
    url = "http://localhost:11434/api/generate"
    headers = { "Content-Type": "application/json" }
    
    data = {
        "model": model,
        "prompt": prompt,
        "stream": False,
        "options": {
            "temperature": temperature,
            "seed": 42,
            "num_gpu": 60
        }
    }
    if context_in:
        data["context"] = context_in
    
    try:
        response = requests.post(url, headers=headers, data=json.dumps(data))
        response.raise_for_status()
        response_data = response.json()
        
        text_response = response_data.get("response", "").strip()
        new_context = response_data.get("context", [])
        
        return text_response, new_context
    except Exception as e:
        time.sleep(3)
        raise Exception(f"❌ Error saat request API Ollama: {e}")

def open_dataset(__path__):
    """
    Membaca file Excel atau CSV dan memuatnya ke dalam DataFrame pandas.
    """
    try:
        if __path__.endswith('.csv'): df = pd.read_csv(rf"{__path__}")
        elif __path__.endswith('.xlsx'): df = pd.read_excel(rf"{__path__}")
        else: raise Exception(f"Format file tidak didukung: {__path__}")
        return df
    except FileNotFoundError: raise NameError(f"Error: File not found at '{__path__}'")
    except Exception as e: raise Exception(f"Error reading file '{__path__}': {e}")

def labeling(df_path, temperature=1.0, max_retry=5, model="gemma3:27b"):
    """
    Mengorkestrasi proses pelabelan otomatis per-baris dengan siklus ingatan konteks.
    """
    base_name = os.path.splitext(os.path.basename(df_path))[0]
    output_dir = os.path.join("results", base_name)
    os.makedirs(output_dir, exist_ok=True)
    print(f"📂 Direktori output: {output_dir}")

    progress_path = os.path.join(output_dir, f"{base_name}_progress.xlsx")
    full_output_path = os.path.join(output_dir, f"{base_name}_full_labeled.xlsx")
    
    if os.path.exists(full_output_path):
        print(f"\n❌ PEKERJAAN SELESAI: File '{os.path.basename(full_output_path)}' sudah ada.")
        return

    print(f"📖 Membaca dataset asli: {df_path}")
    df_master = open_dataset(df_path)
    total_rows = len(df_master)

    if os.path.exists(progress_path):
        print(f"📖 Melanjutkan progres dari: {os.path.basename(progress_path)}")
        df_progress = open_dataset(progress_path)
    else:
        print("📖 Memulai pekerjaan baru.")
        df_progress = df_master.copy()
    
    if "label" not in df_progress.columns: df_progress["label"] = pd.Series(dtype='object')
    if "justifikasi" not in df_progress.columns: df_progress["justifikasi"] = pd.Series(dtype='object')
    df_progress['label'] = df_progress['label'].astype('object')
    df_progress['justifikasi'] = df_progress['justifikasi'].astype('object')

    try:
        prompt_path = "prompt/labeling_sentimen_ptn.txt"
        with open(prompt_path, "r", encoding="utf-8") as f:
            system_prompt_content = f.read()
        print(f"✅ Berhasil memuat prompt dari {prompt_path}")
    except FileNotFoundError:
        print(f"❌ Error: file '{prompt_path}' tidak ditemukan.")
        return
        
    allowed_labels = {"POSITIF", "NEGATIF", "NETRAL", "TIDAK RELEVAN"}
    reset_interval = 100
    row_counter_in_cycle = 0
    ollama_context = None

    print("\n🏁 Memulai proses pelabelan per-baris...")
    for index, row in tqdm(df_progress.iterrows(), total=total_rows, desc="Labeling Progress"):
        if pd.notna(row.get('label')) and row.get('label') != "":
            continue

        current_text = row["full_text"]
        print(f"🔄 Memproses baris #{index + 1}: {current_text}")
        if row_counter_in_cycle == 0:
            print(f"\n🔄 Memulai siklus baru (Baris #{index + 1}). Mengirim konteks penuh.")
            current_prompt = f"{system_prompt_content}\nSekarang, labeli teks ini:\n1. {current_text}"
            ollama_context = None
        else:
            prompt_number = row_counter_in_cycle + 1
            current_prompt = f"\n{prompt_number}. {current_text}"
        
        attempts = 0
        success = False
        while not success and attempts < max_retry:
            attempts += 1
            try:
                output, new_context = ollama_generate_stateful(
                    prompt=current_prompt, 
                    context_in=ollama_context, 
                    model=model, 
                    temperature=temperature
                )
                ollama_context = new_context
                
                print(f"📝 Output (Baris #{index + 1}, percobaan {attempts}):\n{output}\n")
                
                # <-- PERUBAHAN DI SINI: Menambahkan spasi di dalam [ ] pada regex
                match_label = re.search(r'^\d*\.*\s*([A-Z_ ]+)', output)
                label = match_label.group(1).strip() if match_label else "TIDAK_VALID"

                if label not in allowed_labels:
                    print(f"\n❌ Error KONTEN (Baris #{index + 1}): Label '{label}' tidak valid. Mencoba lagi...")
                    ollama_context = None
                    row_counter_in_cycle = 0
                    time.sleep(2)
                    continue

                match_just = re.search(r'Justifikasi:\s+(.*)', output)
                justification = match_just.group(1).strip() if match_just else ""

                df_progress.loc[index, 'label'] = label
                df_progress.loc[index, 'justifikasi'] = justification
                success = True

            except Exception as e:
                print(f"\n❌ Error API (Baris #{index + 1}, percobaan {attempts}): {e}")
                time.sleep(5)
        
        if success:
            row_counter_in_cycle += 1
        else:
            print(f"❌ Gagal memproses baris #{index + 1} setelah {max_retry} percobaan. Melewati.")
            row_counter_in_cycle = 0
            ollama_context = None

        if row_counter_in_cycle >= reset_interval:
            row_counter_in_cycle = 0
            ollama_context = None
        
        if (index + 1) % reset_interval == 0 or (index + 1) == total_rows:
            print(f"\n💾 Menyimpan checkpoint kemajuan di baris #{index + 1}...")
            df_progress.to_excel(progress_path, index=False)

    print("\n🏁 Proses iterasi selesai.")
    df_progress.to_excel(full_output_path, index=False)
    print(f"✅ Semua baris telah diproses! Hasil akhir disimpan di: {full_output_path}")
    if os.path.exists(progress_path):
        os.remove(progress_path)

def main(filename, model="gemma3:27b"):
    os.makedirs("datasets", exist_ok=True)
    os.makedirs("results", exist_ok=True)
    os.makedirs("prompt", exist_ok=True)

    dataset_path = f"datasets/{filename}.csv"
    if not os.path.exists(dataset_path):
        dataset_path = f"datasets/{filename}.xlsx"
        if not os.path.exists(dataset_path):
            print(f"❌ Error: File dataset tidak ditemukan di 'datasets/{filename}.[csv/xlsx]'")
            return
    
    labeling(df_path=dataset_path, model=model)

if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Skrip pelabelan data otomatis per-baris menggunakan Ollama.",
        formatter_class=argparse.RawTextHelpFormatter
    )
    parser.add_argument("filename", type=str, help="Nama dasar file dataset (tanpa ekstensi).\nContoh: 'data_tweet_2024'")
    parser.add_argument("--model", type=str, default="gemma3:27b", help="Model Ollama yang digunakan.\nDefault: gemma3:27b")
    args = parser.parse_args()
    main(args.filename, args.model)