FROM python:3.12-slim
RUN pip install --no-cache-dir torch --index-url https://download.pytorch.org/whl/cpu \
 && pip install --no-cache-dir sentence-transformers
WORKDIR /app
COPY app.py .
ENV HF_HOME=/models
EXPOSE 8099
CMD ["python", "app.py"]
