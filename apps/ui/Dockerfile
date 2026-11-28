FROM node:20-slim
WORKDIR /app
COPY . .
RUN npm ci || npm i
CMD ["npm", "run", "dev", "--", "--host", "0.0.0.0"]
