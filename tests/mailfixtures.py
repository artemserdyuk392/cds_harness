"""Синтетические письма, повторяющие структуру реальных (по обезличенной диагностике 60 писем): 8-битные строки в cp1251, метки кодировки врут
(PR_MESSAGE_CODEPAGE 1252, PR_INTERNET_CPID 20866), нет собственного HTML-потока, HTML лежит внутри RTF (\\fromhtml1, \\ansicpg1251, \\fcharset204),
plain – урезанная копия, транспортный заголовок с Date. Настоящих данных здесь нет."""

from __future__ import annotations

import msgfactory

HEADERS = "Message-ID: <%s@example.org>\r\nDate: Fri, 20 Nov 2026 12:30:00 +0300\r\n"

# Рассылка: вёрстка вложенными таблицами, прехедер, условный комментарий Outlook, логотип, ссылки, пиксель, таблица данных.
NEWS = """<html><head><meta http-equiv=Content-Type content="text/html; charset=windows-1251"><style>td{color:red}</style></head><body>
<div style="display:none;max-height:0;overflow:hidden">Прехедер: не показывать</div>
<!--[if mso]><v:roundrect href="https://example.org/open"><center>Открыть отчёт</center></v:roundrect><![endif]-->
<table role="presentation" width="100%"><tr><td align=center>
<table width=600><tr><td><img src="cid:logo@x" width=120 height=40 alt="logo.png"></td></tr>
<tr><td><h1>Итоги квартала</h1><p>Здравствуйте! Подробности в <a href="https://example.org/report?id=7">отчёте</a>.</p>
<p><a href="https://example.org/open" style="background:#06c;color:#fff">Открыть отчёт</a></p></td></tr>
<tr><td><table border=1 cellpadding=3><tr><th>Подразделение</th><th>Выручка, млн</th><th>План, %</th></tr>
<tr><td>Москва</td><td>120,5</td><td>104</td></tr><tr><td>Казань</td><td>48,2</td><td>97</td></tr></table></td></tr>
<tr><td><p>Контакты: <a href="mailto:team@example.org">team@example.org</a></p><img src="http://t.example.org/p.gif" width=1 height=1></td></tr>
</table></td></tr></table></body></html>"""
NEWS_CELLS = ["Подразделение", "Выручка, млн", "План, %", "Москва", "120,5", "104", "Казань", "48,2", "97"]
NEWS_URL = "https://example.org/report?id=7"
NEWS_HIDDEN = ["Прехедер", "td{color", "logo.png", "t.example.org"]
NEWS_BUTTON = "Открыть отчёт"                    # кнопка есть и в видимой части, и в условном комментарии [if mso]: в КЗ она одна
NEWS_PLAIN = "Итоги квартала\r\nЗдравствуйте! Подробности в отчёте."

# Письмо с таблицей данных и обычным текстом.
DATA = """<html><body><p>Коллеги, цифры за ноябрь:</p>
<table border=1><tr><th>Статья</th><th>Сумма, тыс.</th><th>Комментарий</th></tr>
<tr><td>Аренда</td><td>1 500</td><td>без изменений</td></tr>
<tr><td>Связь | интернет</td><td>300</td><td>рост на 10 %</td></tr>
<tr><td colspan=2>Итого</td><td>1 800</td></tr></table>
<p>Вопросы – в ответ на это письмо.</p></body></html>"""
DATA_CELLS = ["Статья", "Сумма, тыс.", "Комментарий", "Аренда", "1 500", "без изменений", "300", "рост на 10 %", "Итого", "1 800"]
DATA_PLAIN = "Коллеги, цифры за ноябрь:\r\nВопросы – в ответ на это письмо."

# Ответ с цитатой Outlook в HTML: блок с границей сверху и «От: … Отправлено: …».
REPLY = """<html><body><div class=WordSection1><p>Согласовано, спасибо. Жду отчёт к пятнице.</p>
<div style="border:none;border-top:solid #E1E1E1 1.0pt;padding:3.0pt 0cm 0cm 0cm"><p class=MsoNormal><b>От:</b> Петров Пётр<br><b>Отправлено:</b> 19 ноября 2026 г. 10:00<br><b>Кому:</b> Иванов Иван<br><b>Тема:</b> Отчёт</p></div>
<p>Прошу согласовать отчёт за ноябрь, цифры в приложении.</p></div></body></html>"""
REPLY_NEW = "Согласовано, спасибо. Жду отчёт к пятнице."
REPLY_OLD = "Прошу согласовать отчёт за ноябрь"

# Списки Word.
WORDLIST = """<html><body><p class=MsoNormal>План на неделю:</p>
<p class=MsoListParagraphCxSpFirst><![if !supportLists]><span style='mso-list:Ignore'>·<span>&nbsp;&nbsp;</span></span><![endif]>подготовить отчёт</p>
<p class=MsoListParagraphCxSpLast><![if !supportLists]><span style='mso-list:Ignore'>·<span>&nbsp;&nbsp;</span></span><![endif]>согласовать бюджет</p>
<p class=MsoNormal>Спасибо!</p></body></html>"""


def real_msg(path, html, plain, subject, mid, sender="Рассылка", sender_addr="news@example.org", fcharset=204, attachments=(), inline=(),
             to=(("Петров Пётр", "petrov@example.org"),)):
    """Письмо в структуре реальных: 8-битные строки cp1251, метки 1252 и KOI8-R, HTML только внутри RTF, plain урезан, транспортный заголовок."""
    msgfactory.build_msg(path, subject=subject, body=plain, sender=sender, sender_addr=sender_addr, ansi="cp1251", codepage=1252, internet_cp=20866,
                         rtf_html=html, fcharset=fcharset, headers=HEADERS % mid, attachments=list(attachments), inline=list(inline), to=to)
    return path


def tracking_letter(n: int = 14):
    """Рассылка, у которой Outlook дописал в plain адрес после каждой ссылки: (html, plain, список видимых фраз).
    В HTML: n абзацев с одной ссылкой, кнопка и её дубль в условном комментарии [if mso]. В plain: те же фразы, но после каждой ссылки
    длинный трекинговый адрес в угловых скобках, [cid:…] на месте логотипа и <mailto:…>."""
    phrases, html, plain = [], ["<html><body><!--[if mso]><v:roundrect href=\"https://example.org/all\"><center>Все новости недели</center></v:roundrect><![endif]-->"], []
    html.append("<p><img src=\"cid:logo@x\" alt=\"\"></p>")
    plain.append("[cid:image001.png@01DB1234.5678ABCD]")
    for i in range(1, n + 1):
        phrase = "Новость %d: подробности о проекте %d читайте в материале" % (i, i)
        url = "https://track.example.org/click?uid=AAAA%04d&campaign=weekly&sig=%s&redirect=https%%3A%%2F%%2Fexample.org%%2Fnews%%2F%d" % (i, "x" * 140, i)
        phrases.append(phrase)
        html.append("<p>%s <a href=\"%s\">по ссылке</a>.</p>" % (phrase, url))
        plain.append("%s по ссылке <%s>." % (phrase, url))
    html.append("<p><a href=\"https://example.org/all\">Все новости недели</a></p><p>Связаться: <a href=\"mailto:news@example.org\">news@example.org</a></p></body></html>")
    plain.append("Все новости недели <https://example.org/all>")
    plain.append("Связаться: news@example.org <mailto:news@example.org>")
    return "".join(html), "\r\n".join(plain), phrases


# Письмо, у которого в условном комментарии Outlook есть текст, которого нет вне комментария (его нельзя терять).
COND_UNIQUE = """<html><body><p>Основной текст письма про планы на квартал и ответственных.</p>
<!--[if mso]><p>Только для Outlook: подробный регламент доступен в приложенном файле.</p><![endif]-->
<!--[if !mso]><!--><p>Кнопка для остальных клиентов</p><!--<![endif]-->
<!--[if mso]><p>Кнопка для остальных клиентов</p><![endif]-->
<!--[if gte mso 9]><xml><o:OfficeDocumentSettings><o:AllowPNG/><o:PixelsPerInch>96</o:PixelsPerInch></o:OfficeDocumentSettings></xml><![endif]-->
<!--[if mso]><table><tr><td>Только для Outlook: подробный регламент доступен в приложенном файле.</td></tr></table><![endif]-->
</body></html>"""
COND_UNIQUE_TEXT = "Только для Outlook: подробный регламент доступен в приложенном файле."
