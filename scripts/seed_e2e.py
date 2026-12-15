"""清理端到端种子数据。"""
import sqlite3

conn = sqlite3.connect(r"data\pxe.db")
conn.execute("DELETE FROM job_machines WHERE job_id='job-e2e'")
conn.execute("DELETE FROM jobs WHERE id='job-e2e'")
conn.execute("DELETE FROM machines WHERE id='m-e2e'")
conn.execute("DELETE FROM images WHERE id='img-e2e'")
conn.commit()
print("cleaned")
