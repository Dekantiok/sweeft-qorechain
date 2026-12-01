from django.urls import path

from . import views, wallet

app_name = "participants"

urlpatterns = [
    path("dashboard/", views.dashboard, name="dashboard"),
    path("api/wallet/challenge/", wallet.challenge, name="wallet_challenge"),
    path("api/wallet/login-tx/", wallet.login_tx, name="wallet_login_tx"),
    path("api/wallet/verify/", wallet.verify, name="wallet_verify"),
    path("api/wallet/logout/", wallet.logout, name="wallet_logout"),
    path("api/wallet/convert/", wallet.address_convert, name="wallet_convert"),
    path("api/wallet/native/prepare/", wallet.native_prepare, name="wallet_native_prepare"),
    path("api/wallet/deposit-vault/", wallet.deposit_vault_address, name="wallet_deposit_vault"),
    path("api/wallet/mobile/start/", wallet.mobile_start, name="mobile_start"),
    path("api/wallet/mobile/challenge/<str:code>/", wallet.mobile_challenge, name="mobile_challenge"),
    path("api/wallet/mobile/<str:code>/status/", wallet.mobile_status, name="mobile_status"),
    path("api/wallet/mobile/<str:code>/verify/", wallet.mobile_verify, name="mobile_verify"),
    path("wallet/mobile/<str:code>/", __import__("apps.participants.mobile_views", fromlist=["mobile_login_page"]).mobile_login_page, name="mobile_login_page"),
]
