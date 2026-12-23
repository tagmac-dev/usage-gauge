# usage-gauge

See how much of your own computer is in use: CPU and GPU on two dials, plus memory, averages and the whole day minute by minute.

![The page: two dials, a table of averages and a line for the day](screenshot.png)

We built the first version to watch a rented GPU computer that we pay for by the hour and to see how much of it stood idle. This is the simple version, for any computer.

## Start

You need Python 3.9 or later.

```
python -m pip install psutil
python usage_gauge.py
```

The page opens at http://127.0.0.1:8790/. `Ctrl+C` stops it.

One reading in the terminal, without the page:

```
python usage_gauge.py --once
```

## What it reads

| | Windows | Linux | macOS |
|---|---|---|---|
| CPU, memory | yes | yes | yes, through psutil |
| NVIDIA GPU | `nvidia-smi` | `nvidia-smi` | no |
| Other GPUs | Windows' own GPU counters | no | no |

Tested on Windows 11 with an Intel GPU, and on Linux for CPU and memory. This version has not been run on an NVIDIA card or on macOS yet. If you try it there, please open an issue and say what you saw.

- With several NVIDIA cards, choose one with `--gpu 1`.
- For other GPUs, the load is that of the busiest engine (3D, video and so on), the way Task Manager shows it. GPU memory is the amount in use; the total is not shown.
- A value that cannot be read is shown as "no reading" or a dash, never as 0.

## Your data

The page is served on 127.0.0.1, so only your computer can open it. Nothing is sent anywhere.

One line per minute is written to `.usage-gauge` in your home folder, one file per day. The files are never deleted by the program. Use `--history FOLDER` for another place, or `--no-history` to write nothing.

## Tests

```
python -m unittest discover tests
```

## Licence

GNU Affero General Public License, version 3 or later. See [LICENSE](LICENSE).

Made by [tagmac.dev](https://tagmac.dev/en/open-source/).
