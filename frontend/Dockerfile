# Étape 1 : construire l'interface avec Vite
FROM node:22 AS build
WORKDIR /app

COPY package*.json ./
RUN npm ci

COPY . .
# L'adresse du backend est "gravée" dans l'interface au moment de la construction
ARG VITE_API_URL=http://localhost:8000
ENV VITE_API_URL=$VITE_API_URL
RUN npm run build

# Étape 2 : servir les fichiers construits avec Nginx (un petit serveur web)
FROM nginx:alpine
COPY --from=build /app/build /usr/share/nginx/html
EXPOSE 80
CMD ["nginx", "-g", "daemon off;"]
