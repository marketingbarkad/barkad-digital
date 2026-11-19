from django.contrib import admin
from django.urls import path

from commerce import api, web

admin.site.site_header = "Barkad Digital · Back Office"
admin.site.site_title = "Barkad Digital"

urlpatterns = [
    path("", web.storefront, name="storefront"),
    path("office/", web.office, name="office"),
    path("office/content/", web.content_office, name="content_office"),
    path("pages/<slug:language>/<slug:slug>/", web.company_page, name="company_page"),
    path("sitemap.xml", web.sitemap, name="sitemap"),
    path("robots.txt", web.robots, name="robots"),
    path("admin/", admin.site.urls),
    path("api/v1/health", api.health),
    path("api/v1/auth/login", api.login),
    path("api/v1/auth/challenges", api.challenge),
    path("api/v1/auth/verify", api.verify),
    path("api/v1/auth/logout", api.logout),
    path("api/v1/me/contexts", api.me),
    path("api/v1/catalog/products", api.catalog),
    path("api/v1/cart/quote", api.quote),
    path("api/v1/orders", api.order_collection),
    path("api/v1/orders/<uuid:order_id>", api.detail),
    path("api/v1/orders/<uuid:order_id>/actions", api.order_action),
    path("api/v1/claims", api.claim_collection),
    path("api/v1/office/dashboard", api.dashboard),
    path("api/v1/office/orders.csv", api.orders_export),
    path("api/v1/content/public", api.public_content),
    path("api/v1/content/drafts", api.content_draft),
    path("api/v1/content/drafts/<uuid:page_id>", api.content_draft),
    path("api/v1/content/<uuid:page_id>/publish", api.content_publish),
    path("api/v1/content/<uuid:page_id>/withdraw", api.content_withdraw),
    path("api/v1/content/<uuid:page_id>/revisions", api.content_revisions),
    path("api/v1/picking-tasks", api.picking),
    path("api/v1/picking-tasks/<uuid:order_id>/actions", api.picking_action),
    path("api/v1/routes", api.route),
    path("api/v1/my/deliveries", api.deliveries),
    path("api/v1/deliveries/<uuid:delivery_id>/actions", api.delivery_action),
    path("api/v1/deliveries/<uuid:delivery_id>/reassign", api.reassign),
    path("api/v1/integration/1c/stock", api.stock),
    path("api/v1/integration/1c/orders", api.exchange_orders),
    path("api/v1/integration/1c/orders/<uuid:event_id>/ack", api.exchange_ack),
]
