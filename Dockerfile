# Multi-DB MCP Server Dockerfile
FROM python:3.11-slim

# Set working directory
WORKDIR /app

# Install system dependencies for psycopg2 and pymongo
RUN apt-get update && apt-get install -y \
    libpq-dev \
    gcc \
    && rm -rf /var/lib/apt/lists/*

# Copy requirements first for better caching
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy source code and config
COPY src/ ./src/
COPY pyproject.toml .
COPY README.md .

# Install the package
RUN pip install --no-cache-dir -e .

# Create cache directory
RUN mkdir -p /app/cache/schema

# Set environment variables
ENV PYTHONUNBUFFERED=1
ENV MCP_PORT=8765
ENV MCP_HOST=0.0.0.0

# Expose port
EXPOSE 8765

# Run the server
CMD ["python", "-m", "multi_db_mcp.server"]
