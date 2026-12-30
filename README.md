# Cudy WR3600 · OpenWrt

[![Проверки LuCI](https://github.com/rmalolin/cudy-wr3600-openwrt/actions/workflows/test.yml/badge.svg?branch=main)](https://github.com/rmalolin/cudy-wr3600-openwrt/actions/workflows/test.yml)
[![Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-blue)](LICENSE)

**Заменить конфиг…** — кнопка в LuCI для обновления профиля AmneziaWG. Новый профиль заменяет единственный активный peer на выбранном интерфейсе. Правила Podkop и текущий DNS сохраняются. На остальных интерфейсах работает обычный импорт.

В репозитории есть [патч](patches/0002-luci-amneziawg-replace.patch), скрипт сборки и тесты. Для установки нужен роутер с уже работающим OpenWrt. Образ прошивки и установщик для заводской ОС сюда не входят.

| Проверенная конфигурация | Значение |
| --- | --- |
| Роутер | Cudy WR3600 V1.0 (R77) |
| Система | OpenWrt 25.12.6-userspace-candidate, локальная сборка 41 |
| Интерфейс | `luci-proto-amneziawg 3.1.0-r1` |
| Маршрутизация | Podkop, IPv4, один активный peer |

## Быстрая проверка

Понадобятся Git, Python 3.10+ и Node.js 22 или 24. Устанавливать пакеты через npm или pip не нужно.

```sh
git clone https://github.com/rmalolin/cudy-wr3600-openwrt.git
cd cudy-wr3600-openwrt
python3 tools/amneziawg.py
```

В Windows используй `python` вместо `python3`. Скрипт загружает [исходный модуль LuCI](https://github.com/Slava-Shchipunov/awg-openwrt/blob/03b62269e2edc168504f057cffaafda11b25ed92/luci-proto-amneziawg/htdocs/luci-static/resources/protocol/amneziawg.js), сверяет SHA-256, применяет патч во временной папке и запускает четыре теста импорта. Доступ к роутеру и профиль VPN для проверки не нужны.

## Сборка для своего интерфейса

1. Сохрани исходный файл `/www/luci-static/resources/protocol/amneziawg.js` с роутера рядом с папкой репозитория под именем `original.js`. Сделай резервную копию сетевых настроек.
2. Замени `vpn_demo` в команде на имя секции UCI своего интерфейса. Укажи новый файл за пределами репозитория.

   ```sh
   python3 tools/amneziawg.py --source ../original.js --section vpn_demo --output ../amneziawg.js
   ```

3. [Установи файл и проверь импорт](docs/install.md). Если контрольная сумма не совпала, остановись и сверь версию модуля. Патч привязан к конкретному исходному файлу.

С параметром `--source` сборка проходит офлайн. Скрипт не подключается к роутеру и отказывается перезаписывать существующий файл.

## Что проверено

На WR3600 проверены загрузка изменённого модуля через LuCI и сохранение файла после перезагрузки. В тестах импорт работает с имитацией LuCI, UCI и RPC. Замену действующего VPN-профиля на устройстве проверяй отдельно.

- [Установка и откат](docs/install.md)
- [Ручное применение патча, импорт и проверка сервисов сборки 41](docs/wr3600-41.md)
- [Как предложить изменение](CONTRIBUTING.md) · [Сообщить об уязвимости](SECURITY.md)

## Лицензия

[Apache-2.0](LICENSE). Патч изменяет обработчики импорта из [Slava-Shchipunov/awg-openwrt](https://github.com/Slava-Shchipunov/awg-openwrt/tree/03b62269e2edc168504f057cffaafda11b25ed92/luci-proto-amneziawg). [Лицензия исходного пакета](https://github.com/Slava-Shchipunov/awg-openwrt/blob/03b62269e2edc168504f057cffaafda11b25ed92/luci-proto-amneziawg/Makefile) также Apache-2.0.

## English

This community patch for the Cudy WR3600 V1.0 replaces a single AmneziaWG peer in LuCI while keeping Podkop routing and DNS intact. Run `python3 tools/amneziawg.py` to test against the pinned upstream module. Use `--source ../original.js --section vpn_demo --output ../amneziawg.js` for an offline build, substituting your UCI interface name. The script only writes a local file. This repository does not distribute firmware images.
