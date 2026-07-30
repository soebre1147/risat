# Django Stripe payments

Полноценное тестовое решение на Django и Stripe с Checkout Session, PaymentIntent, заказами и webhook-синхронизацией.

## Реализовано

- `Item`: `name`, `description`, `price`, `currency`, `active`.
- `GET /item/{id}`: HTML-страница товара с кнопкой Buy.
- `GET /buy/{id}`: server-side `stripe.checkout.Session.create(...)`, возвращает `session.id` и URL Checkout.
- `GET /item/{id}/payment`: пример полноценной Stripe.js Payment Element страницы.
- `GET /payment-intent/{id}`: создаёт PaymentIntent и возвращает `client_secret`.
- `Order` + `OrderItem`: заказ с несколькими товарами, quantity и фиксацией цены на момент заказа.
- `POST /orders`: создание заказа из item IDs и quantities.
- `Discount`: процентная или фиксированная скидка через Stripe Coupon.
- `Tax`: налоговая ставка через Stripe Tax Rate, отображаемая в Checkout.
- Два Stripe keypair (`STRIPE_SECRET_KEY_USD`, `STRIPE_SECRET_KEY_EUR`) с выбором ключа по валюте.
- `POST /stripe/webhook`: проверка подписи и синхронизация статусов `Order` по Checkout Session/PaymentIntent events.
- Django Admin для всех моделей.
- Health-check: `GET /health`.
- Docker, Docker Compose, PostgreSQL через `DATABASE_URL`, Render Blueprint и GitHub Actions CI.

Stripe Coupon/Tax Rate IDs хранятся отдельно для каждой валюты, поэтому объекты разных Stripe-аккаунтов не смешиваются.

## Локальный запуск

```bash
cp .env.example .env
docker compose up --build
```

После запуска:

- товар: `http://localhost:8000/item/1`;
- PaymentIntent UI: `http://localhost:8000/item/1/payment`;
- админка: `http://localhost:8000/admin/`;
- создание администратора: `docker compose exec web python manage.py createsuperuser`.

Добавить товар можно через админку или shell:

```bash
docker compose exec web python manage.py shell
```

```python
from decimal import Decimal
from payments.models import Item
Item.objects.create(
    name="Item 1",
    description="Description",
    price=Decimal("11.11"),
    currency="usd",
)
```

Секретные ключи Stripe должны находиться только в `.env` или в secret storage хостинга и не попадать в GitHub.

## API

### Один товар и Checkout Session

```bash
curl http://localhost:8000/item/1
curl http://localhost:8000/buy/1
```

Ответ `/buy/1`:

```json
{"id": "cs_test_...", "url": "https://checkout.stripe.com/..."}
```

### Создание заказа

```bash
curl -X POST http://localhost:8000/orders \
  -H "Content-Type: application/json" \
  -d '{"items":[{"id":1,"quantity":2}],"discount":"SAVE10","tax_id":1}'
```

Затем используйте возвращённый UUID:

```bash
curl http://localhost:8000/orders/<order-uuid>/buy
curl http://localhost:8000/orders/<order-uuid>/payment-intent
```

### Webhook

Для локальной проверки с установленным Stripe CLI:

```bash
stripe listen --forward-to localhost:8000/stripe/webhook
```

Скопируйте выданный `whsec_...` в `STRIPE_WEBHOOK_SECRET` и перезапустите приложение. Для production webhook endpoint должен быть настроен в Stripe Dashboard.

## Deploy

В репозитории есть `render.yaml`: он создаёт web service на Docker и PostgreSQL database. Перед запуском Blueprint задайте secret environment variables Stripe и `CSRF_TRUSTED_ORIGINS` в Render Dashboard. `RENDER_EXTERNAL_HOSTNAME` автоматически добавляется в `ALLOWED_HOSTS`.

GitHub Actions в `.github/workflows/ci.yml` выполняет Django checks, проверку миграций, тесты и Docker build на каждом push/pull request.

## Проверка

```bash
python manage.py check
python manage.py makemigrations --check --dry-run
python manage.py test
```

Все Stripe-вызовы в тестах замокированы, поэтому тесты не создают реальные платежи.
