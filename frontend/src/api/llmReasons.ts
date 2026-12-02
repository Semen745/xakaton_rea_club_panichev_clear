export const llmReasons: Record<string, string> = {
  scheduled_template: 'Автоматическая подготовка',
  missing_key: 'Ключ GigaChat не задан в .env',
  authorization: 'Ошибка авторизации GigaChat (401)',
  certificate: 'Ошибка TLS-сертификата GigaChat',
  timeout: 'GigaChat не ответил вовремя',
  connection: 'Не удалось подключиться к GigaChat',
  provider_http: 'GigaChat вернул ошибку',
  provider_response: 'Некорректный ответ GigaChat',
  validation: 'Ответ GigaChat не прошёл проверку текста',
};
