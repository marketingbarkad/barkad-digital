from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import Count
from django.http import Http404, HttpResponseForbidden
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

from . import staff
from .access import staff_role
from .models import (
    CampaignDraft, ContentPage, DeliveryPlan, Outbox, Product, SettingsRevision,
    SitePrice, StaffProfile,
)
from .retail_ui import som


def campaign_status(row):
    return {
        'draft': 'Черновик', 'scheduled': 'Запланирована', 'launched': 'Запущена',
        'schedule_blocked': 'Запуск приостановлен',
    }[row.status]


def exchange_status(row):
    return {
        'pending': 'Ожидает отправки', 'acknowledged': 'Принято',
        'transport_error': 'Ошибка связи', 'data_error': 'Ошибка данных',
        'unknown': 'Требуется сверка', 'cancelled': 'Отменён',
    }.get(row.state, row.state)


@never_cache
@login_required
@require_safe
def overview(request, section):
    if not request.user.is_active or staff_role(request.user) != 'director':
        return HttpResponseForbidden()

    sections = {
        'catalog': (
            'Каталог и продукция', ('Артикул', 'Товар', 'Категория', 'Розничная цена', 'Статус'),
            Product.objects.order_by('name', 'pk'),
            lambda row: (row.sku, row.name, row.category, som(row.retail_price_minor),
                         'Активен' if row.active else 'Скрыт'),
        ),
        'pricing': (
            'Цены и прайсы', ('Партнёр', 'Торговая точка', 'Артикул', 'Товар', 'Цена', 'Кратность'),
            SitePrice.objects.select_related('site__company', 'product').order_by('site__company__name', 'site__name', 'pk'),
            lambda row: (row.site.company.name, row.site.name, row.product.sku, row.product.name,
                         som(row.amount_minor), row.multiple),
        ),
        'routes': (
            'Маршруты доставки', ('Маршрут', 'Дата', 'Канал', 'Исполнитель', 'Остановки', 'Статус'),
            DeliveryPlan.objects.select_related('assignee').annotate(stop_count=Count('stops')).order_by('-day', '-pk'),
            lambda row: (row.name, row.day.strftime('%d.%m.%Y'), row.channel.upper(),
                         row.assignee.get_username(), row.stop_count, 'Завершён' if row.closed_at else 'Открыт'),
        ),
        'marketing': (
            'Маркетинг и лояльность', ('Кампания', 'Канал', 'Статус'),
            CampaignDraft.objects.defer('message', 'launch_report').order_by('-updated_at', '-pk'),
            lambda row: (row.name, row.channel, campaign_status(row)),
        ),
        'content': (
            'Контент сайта и приложения', ('Материал', 'Тип', 'Язык', 'Версия'),
            ContentPage.objects.only('title', 'kind', 'language', 'version').order_by('-updated_at', '-pk'),
            lambda row: (row.title, row.get_kind_display(), row.get_language_display(), row.version),
        ),
        'staff': (
            'Сотрудники и доступы', ('Сотрудник', 'Логин', 'Роль', 'Статус'),
            StaffProfile.objects.select_related('user').order_by('user__username', 'pk'),
            lambda row: (row.display_name or row.user.get_username(), row.user.get_username(), row.get_role_display(),
                         {'active': 'Активен', 'invited': 'Приглашён', 'inactive': 'Отключён'}[staff.current_state(row)]),
        ),
        'integrations': (
            'Интеграции и обмен с 1С', ('Заказ', 'Статус обмена', 'Ошибок', 'Код ошибки'),
            Outbox.objects.only('order_id', 'state', 'failures', 'error_code').order_by('-created_at', '-pk'),
            lambda row: (row.order_id, exchange_status(row), row.failures, row.error_code or '—'),
        ),
        'settings': (
            'История настроек', ('Версия', 'Операция', 'Сотрудник', 'Дата'),
            SettingsRevision.objects.select_related('actor').defer('before', 'after', 'reason').order_by('-version'),
            lambda row: (row.version, row.action, row.actor.get_username(), row.created_at),
        ),
    }
    if section not in sections:
        raise Http404
    title, columns, queryset, present = sections[section]
    page = Paginator(queryset, 25).get_page(request.GET.get('page'))
    return render(request, 'commerce/director_overview.html', {
        'title': title, 'columns': columns, 'page': page,
        'rows': [{'values': present(row), 'route_id': row.pk if section == 'routes' else None} for row in page],
    })
