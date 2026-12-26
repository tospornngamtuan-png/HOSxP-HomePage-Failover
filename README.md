# HOSxP Home Page Failover

โปรแกรม Windows สำหรับตรวจสอบ Host สำรองตามลำดับ แล้วอัปเดต URL หน้า Home Page ใน `sys_var` โดยอัตโนมัติ

## ตั้งค่าใช้งาน

1. เปิดโปรแกรม แล้วกด **ตั้งค่า / ทดสอบการเชื่อมต่อ** เพื่อเปิดหน้าต่างตั้งค่า
2. กรอก MySQL Host, Port, Database, Username และ Password
3. กำหนด URL เต็มให้ PC1–PC10 ตามลำดับความสำคัญ เช่น `http://172.16.12.251/pthos`; เว้นเครื่องที่ไม่มีได้
4. กด **บันทึกการตั้งค่า**
5. กด **ทดสอบ MySQL** เพื่อดูค่า `WEB_ANNOUNCE_URL`, `welcome_page` และสถานะ `use_web_announce`
6. กด **เริ่มตรวจสอบ**; URL ของ PC ที่เลือกจะถูกเขียนอัตโนมัติ โดยไม่ต้องกรอก URL ที่หน้าหลัก

ระบบจะ ping hostname ที่อยู่ใน URL ตามลำดับ PC1, PC2, …, PC10 และใช้ URL ของเครื่องแรกที่ตอบสนอง ถ้า PC ลำดับสูงกว่ากลับมา ระบบจะเลือกเครื่องนั้นอีกครั้ง ถ้าไม่มีเครื่องใดตอบสนอง จะคง URL ล่าสุดไว้

เมื่อพบ PC ที่ใช้งานได้ ระบบจะตั้ง `WEB_ANNOUNCE_URL` และ `welcome_page` ให้เป็น URL เต็มเดียวกัน พร้อมตั้ง `use_web_announce` เป็น `Y` ใน transaction เดียวกัน หากแถว `use_web_announce` ไม่มีจะเพิ่มให้ แต่ถ้าไม่พบแถว URL ตัวใดตัวหนึ่งจะ rollback และคงข้อมูลเดิม

การตั้งค่าเดิมที่ใช้ `primary_ip` และ `backup_ip` จะถูกแปลงเป็น URL เต็มของ PC1 และ PC2 โดยอัตโนมัติ

หน้าแรกมีตัวเลือก **เปิดโปรแกรมและเริ่มตรวจสอบอัตโนมัติเมื่อเข้า Windows** ซึ่งตั้งค่าผ่าน Windows Run สำหรับบัญชีผู้ใช้ปัจจุบัน

การตั้งค่าถูกเก็บใน `%APPDATA%\HOSxPHomePageFailover\settings.json` และรหัสผ่านเข้ารหัสด้วย Windows DPAPI สำหรับบัญชี Windows ปัจจุบัน

## Build EXE

```powershell
python -m pip install -r requirements.txt
python -m PyInstaller --onefile --windowed --collect-all mysql.connector --name HOSxP-HomePage-Failover main.py
```

ไฟล์จะอยู่ที่ `dist\HOSxP-HomePage-Failover.exe`. ต้อง build บน Windows; ไม่ต้องติดตั้ง Python บนเครื่องปลายทาง.

บัญชี MySQL ต้องมีสิทธิ์ `SELECT`, `UPDATE` และ `INSERT` บน `sys_var` สำหรับฟังก์ชันทดสอบ/อัปเดต และต้องอนุญาต ICMP ping สำหรับระบบตรวจสอบอัตโนมัติ
