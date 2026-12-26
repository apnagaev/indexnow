# IndexNow для Яндекса в плейбуке OpenResty

После установки запускайте **`install_openresty.yaml`**. Подготовка ключей выполняется перед сборкой, а проверка HTTPS и уведомление Яндекса — после выкладки на оба узла. Отдельно запускать второй плейбук не нужно.

## Установка и переход с прежней версии

На Linux-контроллере нужны Python 3.9+, Ansible с поддержкой фильтра split (ansible-core 2.11+), inventory `hosts` и существующий `/ansible/install_openresty.yaml`. Статика находится в `files/openresty/conf/content/`, в каждом корне сайта есть `sitemap.xml`. В группе `docker` должны быть `docker1` и `docker2` либо их полные доменные имена. Список сайтов хранится в [sites.json](indexnow/sites.json).

Если репозиторий уже клонирован в `/opt/openresty-indexnow`, обновите его. Для первой установки используйте `git clone https://github.com/apnagaev/indexnow.git /opt/openresty-indexnow` вместо `git pull`.

```bash
cd /ansible
git -C /opt/openresty-indexnow pull --ff-only
python3 /opt/openresty-indexnow/integrate.py
python3 /opt/openresty-indexnow/integrate.py --apply
python3 indexnow/indexnow.py plan
```

Первая команда `integrate.py` проверяет подготовленный плейбук через `ansible-playbook --syntax-check`. Для записи нужен `--apply`. Установщик сохраняет резервную копию, добавляет два блока в существующий плейбук и при необходимости обновляет штатную обёртку первой версии. Он сохраняет локальный список сайтов, ключи и историю отправок. Установка сама по себе не публикует сайты и не отправляет URL.

## Как вызвать IndexNow

**Обычная публикация с автоматическим IndexNow**

```bash
cd /ansible
ansible-playbook install_openresty.yaml -i hosts
```

Используйте привычные параметры SSH. Если пользователь и ключ не заданы в inventory, добавьте `--key-file keys/id_ansible -u "$ANSIBLE_USER"`, предварительно задав переменную `ANSIBLE_USER` в оболочке.

**Только план, без изменений, сетевых запросов и отправки**

```bash
cd /ansible
python3 indexnow/indexnow.py plan
```

**Штатная выкладка с отключённым IndexNow на один запуск**

```bash
ansible-playbook install_openresty.yaml -i hosts -e indexnow_enabled=false
```

**Проверить и отправить уже опубликованные изменения без повторного деплоя**

```bash
cd /ansible
python3 indexnow/indexnow.py submit --node docker1.nagaev.biz --node docker2.nagaev.biz
```

Последняя команда подходит после успешной публикации ключей и контента, например после временной ошибки API. Укажите два разных адреса узлов, доступных с контроллера. Скрипт проверит файлы напрямую на обоих узлах и через публичное имя. Если изменений нет, POST к Яндексу не последует. Это не опрос статуса предыдущих запросов.

При запуске с `--check` IndexNow только рассчитывает план. При неполном составе пары или выборочных тегах этапы IndexNow пропускаются. Для первого запуска на новой установке по умолчанию сохраняется исходное состояние без массовой отправки. Уже настроенным сайтам повторная инициализация не нужна.

## Как Яндекс проверяет права на сайт

Пароль от Яндекса и OAuth-токен не нужны. Для каждого домена Python один раз генерирует случайный ключ из 32 шестнадцатеричных символов через `secrets.token_hex(16)`. Копия хранится на контроллере в `~/.local/state/openresty-indexnow/<домен>.key`. В корне сайта публикуется текстовый файл `<ключ>.txt` с тем же значением внутри.

После публикации контроллер сравнивает HTML с предыдущим снимком по SHA-256. Для каждого домена с изменениями он отправляет отдельный HTTPS POST на [API Яндекса](https://yandex.com/indexnow). Пример тела запроса с вымышленными данными приведён ниже.

```json
{
  "host": "example.org",
  "key": "0123456789abcdef0123456789abcdef",
  "urlList": ["https://example.org/articles/new.html"]
}
```

Яндекс проверяет, что по адресу `https://example.org/0123456789abcdef0123456789abcdef.txt` доступен этот же ключ. Возможность разместить файл подтверждает контроль над сайтом. Ключ не даёт доступа к кабинету Вебмастера. Файл должен быть доступен без авторизации, но его адрес и значение не следует публиковать в Git, логах общего доступа или sitemap.

HTTP 202 означает ожидание проверки нового ключа. Скрипт запоминает такие URL без постоянных повторов. HTTP 200 подтверждает приём соответствующего запроса. Ни один код не подтверждает попадание страницы в поиск. Проверяйте обход и индексацию в [Яндекс Вебмастере](https://webmaster.yandex.ru/).

[Подробная инструкция и откат](indexnow/README.md) · [Ключ IndexNow](https://yandex.ru/support/webmaster/ru/indexnow/key) · [API Яндекса](https://yandex.ru/support/webmaster/ru/indexnow/reference)

## Сайты проекта

[Whereit](https://whereit.ru/) · [MyWiki](https://mywiki.nagaev.biz/) · [MyPhoto](https://myphoto.nagaev.biz/) · [MyCloud](https://mycloud.nagaev.biz/) · [MyTalk](https://mytalk.nagaev.biz/) · [FamilyTime](https://myfamilytime.nagaev.biz/) · [WorkTime](https://myworktime.nagaev.biz/)

Новости проекта в [Telegram](https://t.me/nagaevproject) и [MAX](https://max.ru/channel_nagaevproject).
