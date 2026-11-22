# Farm service template

1. Замените `SERVICE` в `main.py` на slug сервиса.
2. Реализуйте одно ключевое действие: вход → результат.
3. На каждом шаге воронки вызывайте `record_event(service, stage)`.
4. После успешной оплаты вызывайте `record_revenue(service, amount_rub)`.
5. Проверьте `/health` и `/metrics`.
6. Добавьте сервис в `config/farm.yaml` PainMiner с порогами keep/kill.
