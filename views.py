from html import escape
from fastapi.responses import HTMLResponse
from config import PRIVACY_URL, TERMS_URL
from security import csrf

def e(value):return escape(str(value if value is not None else ""),quote=True)

def hidden(name,value):return f'<input type="hidden" name="{e(name)}" value="{e(value)}">'

def form(request,action,content,button,cls=""):
    return f'<form method="post" action="{e(action)}" class="{e(cls)}">{hidden("csrf",csrf(request))}{content}<button type="submit">{e(button)}</button></form>'

def page(request,title,content,nav=True):
    links='<a href="/onboarding">Onboarding</a><a href="/assets">Cuentas conectadas</a>' if nav else ""
    if nav:links+=form(request,"/logout","","Salir","logout")
    footer=""
    if PRIVACY_URL:footer+=f'<a href="{e(PRIVACY_URL)}" rel="noopener noreferrer">Privacidad</a>'
    if TERMS_URL:footer+=f'<a href="{e(TERMS_URL)}" rel="noopener noreferrer">Términos</a>'
    return HTMLResponse(f'''<!doctype html><html lang="es"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Oraneta | {e(title)}</title>
<link rel="stylesheet" href="/static/oraneta.css"></head><body>
<header><div class="brand"><div class="brand-logo"><img src="/static/Logo_Oraneta_Transparente.webp" alt="Oraneta" width="152" height="152"></div><span>Onboarding</span></div><nav>{links}</nav></header>
<main><h1>{e(title)}</h1>{content}</main><footer>{footer}</footer></body></html>''')

def link(url,label):return f'<a class="button" href="{e(url)}">{e(label)}</a>'

def label_input(label,name,type_="text",placeholder="",required=False,maxlength=200):
    return f'<label for="{e(name)}">{e(label)}</label><input id="{e(name)}" name="{e(name)}" type="{e(type_)}" placeholder="{e(placeholder)}" maxlength="{maxlength}" {"required" if required else ""}>'

def login_page(request, message=""):
    fields = label_input(
        "Usuario de Oraneta", "username", required=True
    ) + label_input(
        "Contraseña de Oraneta", "password",
        "password", required=True
    )

    content = (
        '<section class="narrow">'
        '<p>Acceso exclusivo para administradores y revisores autorizados.</p>'
        '<p>Utiliza únicamente las credenciales asignadas por Oraneta. '
        'No introduzcas contraseñas ni códigos de Facebook, '
        'Instagram, WhatsApp o Meta.</p>'
        + (f'<p class="error">{e(message)}</p>' if message else "")
        + form(request, "/login", fields, "Acceder a Oraneta")
        + '<p><a href="/">Volver a la página principal</a></p>'
        + '</section>'
    )

    return page(request, "Acceso administrativo de Oraneta", content, False)
