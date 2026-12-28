# Kinescope HLS collector

Збирач прямих HLS-посилань зі сторінки [sportcast.online](https://sportcast.online/events).

## Що робить

- Отримує список подій з `https://sportcast.online/api/events`.
- Обробляє тільки події зі статусом `live` або `upcoming`.
- Відкриває Kinescope iframe та дістає `playlist[].sources.hls.src`.
- Зберігає назви команд, спорт, лігу, статус, Kinescope ID, час у часовому поясі `Europe/Kyiv` та прямі `.m3u8`.
- Помилки окремих матчів записує в JSON і продовжує збір інших.

Завершені події не обробляються.

## Ручний запуск

1. Відкрий вкладку **Actions** цього репозиторію.
2. Вибери **Update Kinescope streams**.
3. Натисни **Run workflow**.
4. Після завершення результат буде у файлі `data/kinescope.json`.

Автоматичного розкладу немає: workflow запускається тільки вручну.

## Формат даних

Основний файл: `data/kinescope.json`.

- `datetime_kyiv` — дата/час ISO 8601 з київським UTC offset.
- `datetime_kyiv_display` — дата/час для відображення.
- `m3u8` — основне посилання.
- `streams` — усі знайдені HLS-варіанти плейлиста.
- `errors` — події, які не вдалося обробити.

Часові мітки API без часового поясу трактуються як UTC перед конвертацією в Київ.
