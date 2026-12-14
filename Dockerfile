# Бот курса Luau. Сборка: docker build -t luaokurs .
# Запуск: docker run -d --restart=always --env-file .env -v luaokurs-data:/app/data luaokurs
FROM python:3.13-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app
COPY content ./content
# data/ — база учеников и ключ telegra.ph: подключайте постоянный диск, иначе прогресс пропадёт
VOLUME /app/data
CMD ["python", "-m", "app.main"]
