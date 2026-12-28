# Щоденник самоспостереження

Система зберігає симптоми й вимірювання, підраховує статистику та показує навчальні попередження про відхилення від персонального діапазону. Користувач керує власним щоденником, а редактор перевіряє й публікує версії правил.

## Компоненти й технології

- `app/`, `migrations/` — JSON API на Python і FastAPI, PostgreSQL, SQLAlchemy, Alembic, JWT та Argon2. Ollama структурує описи симптомів за згодою користувача.
- `web/` — браузерний клієнт на HTML, CSS і JavaScript.
- `iot/` — спільне ядро C++17 для моделі й прошивки ESP32, віртуальний BLE/GATT на Bumble та Python-приймач із чергою SQLite.

## Залежності

Windows, 64-бітна збірка Python 3.12 або 3.13, PostgreSQL 16, OpenSSL, Ollama та Visual Studio Build Tools із підтримкою C++. Команди виконуються в **Developer PowerShell for VS 2022** у корені проєкту. Додайте `openssl.exe` та каталог `bin` PostgreSQL до `PATH`. Для PostgreSQL також можна задати `POSTGRES_BIN`. У кожній консолі зі скриптом запуску виконайте `Set-ExecutionPolicy -Scope Process Bypass -Force`.

## Запуск

1. Створіть середовище та встановіть залежності.

   ```powershell
   python -m venv .local/venv
   & .\.local\venv\Scripts\python.exe -m pip install -r requirements.txt
   ```

2. Запустіть Ollama з локальним доступом в окремій консолі. Якщо служба вже працює, використайте її.

   ```powershell
   $env:OLLAMA_HOST = '127.0.0.1:11434'
   $env:OLLAMA_NO_CLOUD = '1'
   ollama serve
   ```

3. Завантажте мовну модель, зберіть IoT-модель і запустіть систему. Скрипт створить локальну базу та сертифікати в `.local/`, застосує міграції та запустить HTTPS-сервер.

   ```powershell
   ollama pull qwen2.5:1.5b
   & .\scripts\run.ps1 build-iot
   & .\scripts\run.ps1 start
   ```

4. В іншій консолі додайте створений локальний ЦС до сховища поточного користувача Windows. У браузері з власним сховищем сертифікатів імпортуйте `.local/tls/ca.pem` у профіль браузера.

   ```powershell
   openssl x509 -in .local/tls/ca.pem -outform DER -out .local/tls/ca.cer
   Import-Certificate -FilePath (Resolve-Path .local/tls/ca.cer).Path -CertStoreLocation Cert:\CurrentUser\Root
   ```

   [Вебінтерфейс](https://localhost:8443/) · [Swagger UI](https://localhost:8443/docs)

5. Зареєструйте обліковий запис через `POST /auth/register` у Swagger і ввійдіть у вебінтерфейс. У другій консолі запустіть приймач, введіть ті самі облікові дані та виконайте `seans`. Вимірювання з’являться в розділі «Історія».

   ```powershell
   & .\scripts\run.ps1 iot
   ```

   Для доступу до редактора правил надайте роль окремому зареєстрованому обліковому запису командою `& .\scripts\run.ps1 admin -AdminArgs @('promote', 'editor@example.org')`, підставивши його адресу.

## Тести

Поки стенд працює, виконайте в Developer PowerShell. Скрипт створить окрему тимчасову БД для серверних тестів і перевірить ядро C++ та Python-приймач.

```powershell
& .\scripts\run.ps1 test
```
