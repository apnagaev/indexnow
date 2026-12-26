# IndexNow для Яндекса через Ansible и OpenResty

Плейбук публикует статические сайты через существующий `install_openresty.yaml` и сообщает Яндексу о новых, изменённых и удалённых страницах. Перед отправкой он проверяет ключ, карту сайта и изменения по HTTPS на двух узлах OpenResty и через доменное имя.

Скрипт сравнивает содержимое HTML. Если изменилась только дата файла или порядок адресов в карте, нового запроса в Яндекс не будет.

## Установка на контроллере

В примере проект Ansible находится в `/ansible`. В нём уже должны быть `install_openresty.yaml`, inventory `hosts` с группой `docker` из двух узлов `docker1` и `docker2` и исходники сайтов в `files/openresty/conf/content/`. У каждого сайта своя карта `sitemap.xml` в корне статики. Требуются Linux, Python 3.9+ и ansible-core 2.11+.

Команды для первой установки копируют только плейбук и каталог `indexnow/`. Если файл с таким именем уже есть, `tar -k` сохранит его и сообщит о конфликте.

```bash
git clone https://github.com/apnagaev/indexnow.git /opt/openresty-indexnow
cd /ansible
git -C /opt/openresty-indexnow archive HEAD install_openresty_indexnow.yaml indexnow | tar -xk
```

## Проверка без публикации

```bash
cd /ansible
python3 -B indexnow/test_indexnow.py
python3 indexnow/indexnow.py plan
ansible-playbook install_openresty_indexnow.yaml -i hosts --syntax-check
```

Для запуска одних только тестов достаточно клонировать репозиторий и выполнить `python3 -B indexnow/test_indexnow.py` из его корня. Тесты работают на временных файлах без обращений к Яндексу.

## Публикация

Используйте обычные параметры SSH вашего проекта Ansible. Перед первой выкладкой проверьте [список сайтов](indexnow/sites.json) и [порядок хранения ключей](indexnow/README.md).

```bash
cd /ansible
ansible-playbook install_openresty_indexnow.yaml -i hosts
```

По умолчанию первый запуск создаёт и публикует по одному ключу на домен и сохраняет исходное состояние без массовой отправки страниц. При следующих запусках этот же плейбук передаёт изменения. Уведомление через IndexNow не гарантирует попадания страницы в поиск.

[Подробная инструкция](indexnow/README.md) описывает отдельный режим для 15 статей от 22 декабря 2026 года, проверку ответов 200 и 202, обработку ошибок и откат.

## Сайты проекта

[Whereit](https://whereit.ru/) · [MyWiki](https://mywiki.nagaev.biz/) · [MyPhoto](https://myphoto.nagaev.biz/) · [MyCloud](https://mycloud.nagaev.biz/) · [MyTalk](https://mytalk.nagaev.biz/) · [FamilyTime](https://myfamilytime.nagaev.biz/) · [WorkTime](https://myworktime.nagaev.biz/)

Новости проекта в [Telegram](https://t.me/nagaevproject) и [MAX](https://max.ru/channel_nagaevproject).
