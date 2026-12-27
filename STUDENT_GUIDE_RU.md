# BioStat Studio v0.6.0 — Инструкция для студентов

**BioStat Studio** — бесплатная офлайн-программа для биостатистики и журнальных графиков (аналог GraphPad Prism, работает полностью локально на вашем компьютере).

---

## Как скачать и запустить (2 способа)

### Способ 1 — Самый простой (без установки Python, Windows 10/11 64-bit)
1. Скачайте архив **`BioStatStudio-v0.6.0-Windows-x64.zip`**:
   - с GitHub Releases: https://github.com/gront92-Rom/biostat-studio/releases/latest
   - либо из папки **`Releases\`** на Google Drive.
2. Распакуйте архив в любую папку (например, `C:\BioStatStudio`).
3. Откройте папку `BioStatStudio` и запустите **`BioStatStudio.exe`**.
   - *Если при первом запуске появится окно Windows SmartScreen («Система Windows защитила ваш компьютер»): нажмите **«Подробнее» → «Выполнить в любом случае»**.*

### Способ 2 — Лёгкий архив с исходным кодом (`< 2 МБ`, если установлен Python 3.11+ или `uv`)
1. Скачайте **`BioStatStudio-v0.6.0-Source-QuickInstall.zip`** из [GitHub Releases](https://github.com/gront92-Rom/biostat-studio/releases/latest) (или выполните `git clone https://github.com/gront92-Rom/biostat-studio.git`).
2. Распакуйте и сделайте двойной клик по **`install_and_run.bat`** (или `run_biostat.bat`).
3. При первом запуске скрипт сам создаст изолированное окружение `.venv`, установит библиотеки и откроет программу.

---

## Быстрый старт за 5 минут

1. **Данные из Excel / CSV / GraphPad Prism (`.pzfx`):**
   - Нажмите **New table** (или **Import**), скопируйте таблицу в Excel и нажмите **`Ctrl+V`** прямо в BioStat Studio — программа сама определит заголовки столбцов и сохранит пустые ячейки как пропуски (никогда не заменяет их нулями).
2. **Статистический анализ (`Analyze`):**
   - Выберите метод (t-тест Уэлча, парный t-тест, Mann–Whitney, Wilcoxon, Kruskal–Wallis, One-way / Two-way / RM ANOVA, Mixed Effects LMM, Count GLMM, 4PL Dose–Response, корреляция, PCA и др.).
   - Если в таблице несколько клеток из одного животного/донора (`Animal`/`Donor`), программа предупредит о псевдорепликации и предложит иерархическую модель (LMM) или явное усреднение по биологическим единицам.
3. **Готовый журнальный график (`Create graph`):**
   - После нажатия **Create graph** сразу строится график в точном физическом формате **`90 × 62 мм`** (WYSIWYG — не растягивается при изменении размера окна).
   - Справа открывается панель из 4 вкладок:
     - **`Axes & Text`** — пресеты (`Journal 90 mm`, `Nature 89 mm`, `Biophysical / IEEE`, `Large Text 14–16 pt`, `Slide 16:9`), подписи и единицы осей **X** и **Y**, пределы и шаг делений (`Min`, `Max`, `Step`, `Log X / Log Y`).
     - **`Elements`** — отдельная настройка шрифтов (заголовок, подписи осей, числа, легенда), толщин линий, направления тиков, рамки, прозрачности, цветов серий и позиции легенды.
     - **`Stats`** — добавление проверенных скобок сравнений (`Draw bracket` / `Comparisons…`).
     - **`Bio/Cardio`** — настройки SuperPlots (beeswarm, half-violin, Median/IQR) и кардиофизиологии (кинетические кривые с L-шкалой, Ca²⁺-спарки, Bland–Altman, Poincaré, реституция).
4. **Вставка в PowerPoint и экспорт в статью:**
   - Нажмите зелёную кнопку **`Copy for PowerPoint`** (или **`Ctrl+Shift+C`**) → откройте PowerPoint → **`Ctrl+V`** (вставляется чёткая картинка 300 dpi).
   - Для журналов доступны **SVG**, **PDF (TrueType)**, **EPS**, **PNG (600 dpi)**, **TIFF (300 dpi LZW)** и многопанельная компоновка **`Layout (A–D)`** с кнопкой **QC Audit**.
   - На вкладке **Results** кнопка **Export bundle** сохраняет воспроизводимый ZIP-архив (данные + скрипт Python/R + готовый текст для раздела *Methods* на русском и английском).

---

## Опционально: подключение R-движков (`lme4`, `afex`, `glmmTMB`, `drc`)

Все базовые анализы работают сразу на Python. Если для вашей работы нужны R-модели (`lme4`/`lmerTest`, `afex`/`car`/`emmeans`, `glmmTMB`, `drc`):
```powershell
winget install --id RProject.R
```
Затем установите R-пакеты из папки с программой:
```powershell
Rscript .\scripts\install_r_packages.R
```

---

## Где хранятся ваши проекты?
Ваши таблицы, анализы и графики автоматически сохраняются в локальной базе SQLite:
`C:\Users\<ВашеИмя>\.biostat_studio\biostat_workspace.sqlite`
Исходные данные защищены неизменяемым снимком (`rev 1`), а обновление программы не затрагивает вашу базу.
