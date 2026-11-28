from django.shortcuts import render


def mobile_login_page(request, code: str):
    return render(request, "participants/mobile_login.html", {"code": code})
