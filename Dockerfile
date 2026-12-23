FROM python:3.14.11-alpine3.25
COPY waechter.py status.py /app/
RUN chmod 755 /app && chmod 644 /app/*.py
CMD ["python", "-I", "-B", "/app/waechter.py"]
