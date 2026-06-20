# scraper/clean_db.py

import sys
import os
import sqlite3
import base64
import io
from PIL import Image

# Add current directory to path to allow importing scraper
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from scraper import init_db

def clean_and_resize():
    print("Step 0: Running init_db to ensure migrations are applied...")
    conn = init_db()
    cur = conn.cursor()
    
    print("Step 1: Normalizing signatures...")
    cur.execute("SELECT id, signature FROM posts WHERE signature IS NOT NULL")
    rows = cur.fetchall()
    sig_migrated = 0
    for pid, sig in rows:
        parts = sig.split("|", 2)
        if len(parts) == 3:
            new_sig = f"{parts[0]}|{parts[2]}"
            cur.execute("UPDATE posts SET signature = ? WHERE id = ?", (new_sig, pid))
            sig_migrated += 1
    conn.commit()
    print(f"Normalized {sig_migrated} signatures.")

    print("Step 2: Cleaning duplicates...")
    cur.execute("SELECT id, signature, url, fb_post_id, alert_sent, screenshot FROM posts ORDER BY id ASC")
    all_posts = cur.fetchall()
    
    seen_signatures = {}
    seen_urls = {}
    seen_fb_post_ids = {}
    
    to_delete = set()
    
    for row in all_posts:
        pid, sig, url, fb_id, alert_sent, has_screenshot = row
        
        if sig:
            if sig in seen_signatures:
                seen_signatures[sig].append(row)
            else:
                seen_signatures[sig] = [row]
                
        if url:
            if url in seen_urls:
                seen_urls[url].append(row)
            else:
                seen_urls[url] = [row]
                
        if fb_id:
            if fb_id in seen_fb_post_ids:
                seen_fb_post_ids[fb_id].append(row)
            else:
                seen_fb_post_ids[fb_id] = [row]

    def select_best_to_keep(group):
        sorted_group = sorted(
            group,
            key=lambda x: (x[4] or 0, 1 if x[5] else 0, -x[0]),
            reverse=True
        )
        return sorted_group[0][0]

    for sig, group in seen_signatures.items():
        if len(group) > 1:
            keep_id = select_best_to_keep(group)
            for post in group:
                if post[0] != keep_id:
                    to_delete.add(post[0])
                    
    for url, group in seen_urls.items():
        if len(group) > 1:
            keep_id = select_best_to_keep(group)
            for post in group:
                if post[0] != keep_id:
                    to_delete.add(post[0])
                    
    for fb_id, group in seen_fb_post_ids.items():
        if len(group) > 1:
            keep_id = select_best_to_keep(group)
            for post in group:
                if post[0] != keep_id:
                    to_delete.add(post[0])

    deleted_count = 0
    if to_delete:
        print(f"Deleting {len(to_delete)} duplicate post(s)...")
        for pid in to_delete:
            cur.execute("DELETE FROM posts WHERE id = ?", (pid,))
            deleted_count += 1
        conn.commit()
    else:
        print("No duplicates found.")

    print("Step 3: Resizing existing screenshots...")
    cur.execute("SELECT id, screenshot FROM posts WHERE screenshot IS NOT NULL")
    rows_screenshots = cur.fetchall()
    resized_count = 0
    
    for pid, b64_data in rows_screenshots:
        if not b64_data:
            continue
        try:
            img_bytes = base64.b64decode(b64_data)
            img = Image.open(io.BytesIO(img_bytes))
            width, height = img.size
            if width > 600:
                new_width = 600
                new_height = int((new_width / width) * height)
                img_resized = img.resize((new_width, new_height), Image.Resampling.LANCZOS)
                
                out_bytes = io.BytesIO()
                img_resized.save(out_bytes, format="PNG")
                new_b64 = base64.b64encode(out_bytes.getvalue()).decode("utf-8")
                
                cur.execute("UPDATE posts SET screenshot = ? WHERE id = ?", (new_b64, pid))
                resized_count += 1
                print(f"Resized screenshot for post ID {pid} from {width}x{height} to {new_width}x{new_height}")
        except Exception as e:
            print(f"Error resizing screenshot for post ID {pid}: {e}")
            
    if resized_count > 0:
        conn.commit()
        cur.execute("VACUUM")
        conn.commit()
        print(f"Vacuumed database. Resized {resized_count} screenshot(s).")
    else:
        print("No screenshots required resizing.")
        
    conn.close()
    print("Done database maintenance!")

if __name__ == "__main__":
    clean_and_resize()
