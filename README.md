# HOSxP Home Page Failover

โปรแกรม Windows สำหรับทดสอบการเชื่อมต่อ MySQL และเตรียมระบบสลับ URL ของ HOSxP

## ตั้งค่าใช้งาน

1. เปิดโปรแกรม แล้วกด **ตั้งค่า / ทดสอบการเชื่อมต่อ** เพื่อเปิดหน้าต่างตั้งค่า
2. กรอก MySQL Host, Port, Database, Username และ Password
3. กด **ทดสอบ MySQL** เพื่อทดสอบการเปิด connection เท่านั้น โปรแกรมไม่อ่านหรือเขียนตาราง
4. กด **บันทึกการตั้งค่า** ได้ แม้ยังไม่ได้ตั้งค่า IP หลัก/สำรอง
5. หน้าหลักแสดงสถานะ MySQL และ Host/Database ที่เชื่อมต่อ

## เตรียมระบบสลับ URL

โค้ด SQL สำหรับอ่านและอัปเดต URL เตรียมไว้ใน `main.py` แต่ยังปิดการเริ่มตรวจสอบจนกว่าจะทราบ schema จริง ให้กำหนด `HOMEPAGE_TABLE`, `HOMEPAGE_URL_COLUMN`, `HOMEPAGE_FILTER_COLUMN` และ `HOMEPAGE_FILTER_VALUE` ให้ชี้ไปยังแถว URL เพียงหนึ่งแถว พร้อมกรอก IP หลัก/สำรองและ URL path ในหน้าตั้งค่า จากนั้น build EXE ใหม่

ตัวอย่าง URL: `http://172.16.12.251/pthos` และ `http://172.16.12.155/pthos`

ระบบจะเปลี่ยน URL เมื่อ Host หลัก ping ไม่พบ และเปลี่ยนกลับเมื่อ Host หลักกลับมา โดยจะเขียนฐานข้อมูลเฉพาะเมื่อ URL ต่างจากค่าที่ต้องการ

การตั้งค่าถูกเก็บใน `%APPDATA%\HOSxPHomePageFailover\settings.json` และรหัสผ่านเข้ารหัสด้วย Windows DPAPI สำหรับบัญชี Windows ปัจจุบัน

## Build EXE

```powershell
python -m pip install -r requirements.txt
python -m PyInstaller --onefile --windowed --collect-all mysql.connector --name HOSxP-HomePage-Failover main.py
```

ไฟล์จะอยู่ที่ `dist\HOSxP-HomePage-Failover.exe`. ต้อง build บน Windows; ไม่ต้องติดตั้ง Python บนเครื่องปลายทาง.

การทดสอบ connection ต้องมีสิทธิ์เข้าถึง MySQL ที่ระบุ ส่วนระบบสลับ URL ใช้ ICMP ping ดังนั้น firewall/network policy ต้องอนุญาต ICMP ระหว่างเครื่องตรวจสอบกับ Host หลัก
# HOSxP-HomePage-Failover
# HOSxP-HomePage-Failover
# HOSxP-HomePage-Failover
# HOSxP-HomePage-Failover
# HOSxP-HomePage-Failover
