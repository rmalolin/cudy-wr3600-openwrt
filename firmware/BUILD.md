# Исходники и сборка 41

Для установки достаточно [готового комплекта](INSTALL.md). Здесь описана разработка порта. Образ под конкретную плату создаётся на компьютере владельца. Запуск сборки и тестов не обращается к роутеру.

## Что лежит в релизе

| Файл | Содержимое |
| --- | --- |
| [Установочный комплект](https://github.com/rmalolin/cudy-wr3600-openwrt/releases/download/v41/wr3600-41-installer-linux-x86_64.tar.xz) | Скомпилированное ARM-ядро с шаблоном initramfs, DTB, BusyBox, модули, базовая файловая система со всеми сервисами, упаковщик Linux x86-64, установщик и тесты |
| [Исходники компонентов](https://github.com/rmalolin/cudy-wr3600-openwrt/releases/download/v41/wr3600-41-upstream-sources.tar) | 16 закреплённых архивов, включая Linux, OpenWrt, feeds, BusyBox, SquashFS, AmneziaWG, Podkop, Sing-box, AdGuard Home и youtubeUnblock |
| [Код порта](https://github.com/rmalolin/cudy-wr3600-openwrt/tree/v41/firmware) | Драйверы, адаптация платы, патчи, конфигурация, скрипты сборки, исходники установщика и тесты |
| [SHA256SUMS](https://github.com/rmalolin/cudy-wr3600-openwrt/releases/download/v41/SHA256SUMS) | Контрольные суммы двух архивов |

В основе лежит [порт Cudy WR3600](https://github.com/nomorecoolnicknames/cudy-wr3600-openwrt/tree/ec570a508e3d26cb284e25682acccda1eb6d3969). Адаптация сборки 41 включает обработку перезагрузки и отказов, проверку успешной загрузки и постоянное хранилище `cudy66_data`. В публичном варианте шаблон загрузки получает SHA-256 двух состояний метаданных и полного тома rootfs перед созданием FIT. Таблица исходных параметров платы в `bcm_shim.ko` зарезервирована при компиляции. Установщик заполняет её из проверенного OEM-файла, рабочие MAC берутся с устройства.

Код порта в этом каталоге распространяется по [GPL-2.0-only](LICENSE), если в файле не указана другая лицензия. Оригинальные права и лицензии компонентов сохранены. На отдельное изменение LuCI в корне проекта действует [Apache-2.0](../LICENSE). Закрытые `wl.ko`, `hnd.ko`, `wlshared.ko`, файл параметров радиочасти и прошивка производителя в архивы не входят. Их исходников у проекта нет. Проверки и порядок извлечения находятся в [assemble.py](installer/assemble.py) и [reconstruct_wifi.py](port/tools/reconstruct_wifi.py).

## Подготовка исходников

Для разработки используйте Linux x86-64, путь без пробелов, Bash и Python 3.12. Команды ниже выполняются в одном терминале. Выполняйте компиляцию без прав root.

```bash
sudo apt install build-essential git curl gawk gettext rsync file unzip wget python3 python3-setuptools \
  flex bison bc pkg-config libncurses-dev libssl-dev libelf-dev zlib1g-dev liblzma-dev libattr1-dev \
  cpio zstd xz-utils squashfs-tools u-boot-tools device-tree-compiler
git clone --branch v41 --depth 1 https://github.com/rmalolin/cudy-wr3600-openwrt.git
cd cudy-wr3600-openwrt
repo="$PWD"
mkdir -p ../build41
cd ../build41
build="$PWD"
url=https://github.com/rmalolin/cudy-wr3600-openwrt/releases/download/v41
for f in SHA256SUMS wr3600-41-upstream-sources.tar wr3600-41-installer-linux-x86_64.tar.xz; do
    curl -fLO "$url/$f" || exit 1
done
sha256sum -c SHA256SUMS
tar -xf wr3600-41-upstream-sources.tar
tar -xJf wr3600-41-installer-linux-x86_64.tar.xz
(cd sources && sha256sum -c "$repo/firmware/sources.sha256")
```

Сборка ядра проверена с GCC 14.3.0 из официального архива OpenWrt, GNU make и Debian Bullseye. Использован контейнер `ghcr.io/openwrt/buildbot/buildworker-v3.11.8@sha256:fcebfe9792fa5db122d68fe781c5e45af7abf1ab5968ed1e040b48663aea1528`. Сценарий проверяет SHA-256 инструментария и архивов до распаковки.

```bash
tc=openwrt-toolchain-25.12.6-armsr-armv7_gcc-14.3.0_musl_eabi.Linux-x86_64.tar.zst
curl -fL "https://downloads.openwrt.org/releases/25.12.6/targets/armsr/armv7/$tc" -o "sources/$tc"
cp -R "$repo/firmware" port41
cp -R wr3600-41/payload port41/
JOBS=4 bash port41/rebuild.sh "$build/sources" "$build/kernel"
for f in Image.in fdt.dtb abi_probe.ko bcm_shim.ko; do
    cmp "kernel/out/$f" "wr3600-41/payload/$f" || exit 1
done
```

[rebuild.sh](rebuild.sh) накладывает два патча на Linux 6.6.162 и ставит финальные файлы платы. Ядро собирается в два прохода для включения Ethernet-модулей в initramfs. В `kernel/out` также лежат сборки `amneziawg.ko`, `ubimkvol` и `mksquashfs4` с расширенными параметрами XZ. Для точного повторения образа используется исходный статический BusyBox 1.37.0 из установочного комплекта с проверкой SHA-256. Параметр `REBUILD_BUSYBOX=1` встраивает новый BusyBox из исходников. В этом случае двоичный результат отличается. Не загружайте `Image.in` на устройство.

## Пользовательская система и сервисы

Базовая система собрана из OpenWrt 25.12.6 с LuCI и packages. Коммиты и хеши находятся в [userspace/sources.json](userspace/sources.json). В [config.seed](userspace/config.seed) задан вариант Cortex-A7 с программным ABI для операций с плавающей точкой. Для этой стадии нужен доступ к зеркалам OpenWrt. Полный список установленных пакетов с версиями находится в [world](userspace/files/etc/apk/world).

```bash
cd "$build"
python3 "$repo/firmware/userspace/prepare_userspace.py" "$build/sources" "$build/owrt"
sh "$repo/firmware/userspace/build_userspace.sh" "$build/owrt"
bash "$repo/firmware/services/build-native.sh" "$build/sources" "$build/owrt/source/staging_dir" "$build/native"
```

Для сборки Sing-box и AdGuard Home установите Go 1.27.4 по [закреплённой версии SDK](services/go-inputs.json). Модули Go загружаются по зависимостям из `go.mod` и сверяются с `go.sum`. Базовый профиль не включает эти сервисы в обычный образ armsr. Они поставляются в файловой системе сборки 41.

```bash
bash "$repo/firmware/services/build-go.sh" "$build/sources" "$build/services"
```

Исходники сервисов перечислены в [services/sources.json](services/sources.json). Изменённые init-скрипты, настройки, управление радио, монтирование overlay и проверки работоспособности опубликованы в [userspace/files](userspace/files). Отдельный [патч импорта](../patches/0002-luci-amneziawg-replace.patch) собирается через `python3 tools/amneziawg.py --section awg0 --output ../amneziawg.js` из корня репозитория. Нужен Node.js 22 или 24.

Релиз содержит уже собранный нейтральный `payload/rootfs.tar`. Распаковка и интеграция компонентов, создание SquashFS, персонализация initramfs и проверка FIT выполняются в [installer/assemble.py](installer/assemble.py). Сборка всех пакетов OpenWrt с нуля и их сведение в идентичный базовый tar одной командой не автоматизированы. На рабочую прошивку не ставьте ядро или модули от универсальной сборки armsr.

## Проверки

```bash
cd "$build/wr3600-41"
python3 -B -m unittest discover -s tests
python3 -B tests/boot/check_actual_handlers.py
# Укажите путь к оригинальному ZIP из инструкции
python3 -B tests/offline.py "$HOME/wr41/cudy-2.3.16.zip"
```

На экземпляре WR3600 проверялась исходная сборка 41. Отдельно проверены сборка публичного ядра, формирование пары FIT и SquashFS из архива с синтетическими метаданными, чтение файлов и их прав, обработчики ядра и операции с томами в памяти. Чистую установку публичного комплекта на второй роутер и отказ питания в момент записи не проверяли.
