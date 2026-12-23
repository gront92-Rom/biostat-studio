# BioStat Studio — Быстрый запуск и проверка на домашнем ПК (`DESKTOP-T27JFAE`)

Этот пакет подготовлен на `MiCAM-PC` (`44/44 pytest PASS`, независимые аудиты `ZCode` и `OpenCode`).  
Он **не трогает** системный Python, драйверы/окружения микроскопа и пользовательскую БД (`~/.biostat_studio/`).

## 1. Скопировать на локальный диск (рекомендуется)
Скопируйте папку `BioStat_Studio` с Google Drive на локальный диск, например:
```powershell
robocopy "G:\My Drive\03_Dev_&_Tools\BioStat_Studio" "C:\Users\Roman\biostat-studio" /E /XD .venv backups dist build __pycache__ .pytest_cache
```
*(Можно запускать и из другой локальной папки — жёстких путей в `requirements.lock` больше нет.)*

## 2. Автоматическая установка изолированного окружения и самопроверка (`S9`)
```powershell
cd C:\Users\Roman\biostat-studio
powershell -ExecutionPolicy Bypass -File .\scripts\bootstrap.ps1
```
Что сделает `bootstrap.ps1`:
1. Создаст изолированный `.venv` (Python 3.12 через `uv`, либо `py -3`, либо `python`).
2. Установит точные версии из `requirements.lock` (без путей разработчика).
3. Проверит наличие `Rscript` и выведет отчёт по ОС/архитектуре/свободному месту.
4. Запустит `scripts\self_test.ps1` (`44` теста, включая `4/4 NIST StRD`) и пересоберёт `build_manifest.json` для `DESKTOP-T27JFAE`.

## 3. Запуск интерфейса
Двойной клик по **`run_biostat.bat`** (или `.\.venv\Scripts\python.exe -m biostat_studio`).

## 4. Если хотите включить живые R-движки (`S3` → `S6`)
Установите R (с правами администратора):
```powershell
winget install --id RProject.R
```
Затем установите пакеты:
```powershell
Rscript .\scripts\install_r_packages.R
```
После установки R повторно запустите `.\scripts\self_test.ps1`, чтобы обновить `build_manifest.json` и проверить статус `r_status: available`.

## 5. Безопасное обновление и откат (`S9`)
* Обновление: `powershell -ExecutionPolicy Bypass -File .\scripts\update.ps1` (бэкапит `src/`, `scripts/`, `tests/`, `pyproject.toml`, `requirements.lock`; **не трогает** `~/.biostat_studio/`; при сбое `self_test.ps1` откатывается автоматически).
* Откат: `powershell -ExecutionPolicy Bypass -File .\scripts\rollback.ps1` (атомарный copy-then-swap).
