# Видео из символов

Программа превращает обычное видео в цветное видео из символов (ASCII) на чёрном фоне. Звук сохраняется.

![Окно программы](docs/screenshot.png)

## Установка (Windows)

1. Установите [Python 3.10+](https://www.python.org/downloads/) и отметьте «Add python.exe to PATH».
2. Установите ffmpeg:

   ```powershell
   winget install Gyan.FFmpeg
   ```

3. Скачайте проект: **Code → Download ZIP**, затем распакуйте.
4. Запустите `start.bat`. При первом запуске он сам установит остальное.

## Как пользоваться

Перетащите видео в окно, подберите настройки по предпросмотру и нажмите «Создать видео».

Можно настроить:

- число символов в строке;
- набор символов, в том числе свой;
- цвет: как в видео, белый или любой другой;
- яркость и контраст;
- формат кадра (9:16, 4:3, 1:1, 16:9) и качество.

## Командная строка

```powershell
pip install -r requirements.txt
python ascii_video.py video.mp4 -o result.mp4 --cols 150 --aspect 9:16
python ascii_video.py video.mp4 --chars "01" --color "#00ff5a"
```

Все параметры: `python ascii_video.py --help`.
