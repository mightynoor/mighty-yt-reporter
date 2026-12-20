# Mighty YT Reporter: live YouTube subscriber count widget for Windows

A free desktop widget for YouTube creators. It shows your live subscriber count, today's views and estimated revenue on your Windows desktop, with long videos and Shorts counted separately.

[Download for Windows](https://github.com/mightynoor/mighty-yt-reporter/releases/latest) | [Instagram @mighty_noor](https://www.instagram.com/mighty_noor/) | [YouTube Mighty Noor](https://www.youtube.com/@mightynooor)

![The widget with sample numbers](docs/widget.png)

The numbers in the picture are made up.

## What it shows

- Exact subscriber count
- Views today, in total and split into long videos and Shorts
- Views in the last 60 minutes
- Views on your latest long video and latest Short
- Estimated revenue for the month, and for the last 28 days split into long videos and Shorts

Right-click the widget to hide revenue, keep it on top of other windows, or start it with Windows.

## Read this before you use it

This is an unofficial project. It is not made, approved or supported by YouTube or Google.

It does not use the YouTube API. It opens YouTube Studio in a hidden Microsoft Edge window, signed in as you, and reads the numbers from there. YouTube's [terms of service](https://www.youtube.com/t/terms) restrict automated access, so using this could put your account at risk. Read the terms and decide for yourself.

It can also stop working whenever YouTube changes Studio.

## Install

You need Windows and Microsoft Edge. I have only run it on Windows 11.

1. Download `Mighty YT Reporter Setup.exe` from the [Releases page](https://github.com/mightynoor/mighty-yt-reporter/releases/latest).
2. Open it and click Install. The file is not signed, so Windows may show a warning. If you would rather not trust it, build it yourself with the steps below.
3. Click the yellow line in the widget and sign in to YouTube Studio.
4. When your dashboard opens, close that Edge window.

To remove it, uninstall it from Windows Settings. That also deletes its settings and the saved sign in.

## Your sign in

You sign in on Google's own page in Edge. The widget never asks for your password. The sign in is kept in a separate Edge profile on your PC:

```
%LOCALAPPDATA%\YTWidget\studio-profile
```

Anyone who copies that folder may be able to use your session, so don't share it. "Sign out of Studio" in the right-click menu deletes it.

The widget only talks to YouTube and Google. It has no server and no tracking of its own.

## Limits

- Views update about every 10 seconds and subscribers about every 15 seconds.
- Revenue is YouTube's estimate and is not live.
- The long and Shorts split only counts the 30 videos in Studio's realtime report, so the two can add up to less than the total.
- The hidden browser takes about 700 MB of memory, and sometimes about 1 GB.

## Run or build from source

It is one Python file with no extra packages. I use Python 3.10.

```
python mighty_yt_reporter.py
```

To build the setup file, run `build.bat`. It installs PyInstaller in a local `.venv` folder and writes `Mighty YT Reporter Setup.exe`.

## Who made this

I'm Mighty Noor. I make Hinglish videos about psychology, and I wanted my own channel numbers on my desktop all day, so this widget got made.

If it's useful to you, follow me on Instagram: [@mighty_noor](https://www.instagram.com/mighty_noor/). You can message me there too. For bugs, please open an issue here.

## License

[MIT](LICENSE)
