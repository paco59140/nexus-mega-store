# Commun aux accès HTTP et HTTPS.
root /usr/share/nginx/html;
client_max_body_size 6m;
# Le nom est résolu à chaque requête : le backend peut être recréé sans relancer nginx.
resolver 127.0.0.11 valid=10s;
set $backend http://backend:8000;

add_header X-Content-Type-Options nosniff always;
add_header X-Frame-Options DENY always;
add_header Referrer-Policy no-referrer always;
add_header Permissions-Policy "camera=(), microphone=(), geolocation=()" always;
add_header Content-Security-Policy "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; font-src 'self'; connect-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'" always;

gzip on;
gzip_vary on;
gzip_min_length 1024;
gzip_types text/css application/javascript application/json image/svg+xml;

location /api/ {
  # Le backend pose ses propres en-têtes de sécurité.
  add_header X-Served-By nexus-frontend always;
  proxy_pass $backend;
  proxy_http_version 1.1;
  proxy_set_header Host $http_host;
  proxy_set_header Connection "";
  # Toujours remplacé, jamais recopié depuis le client : il sert au blocage des connexions abusives.
  proxy_set_header X-Real-IP $remote_addr;
  proxy_set_header X-Forwarded-For $remote_addr;
  proxy_set_header X-Forwarded-Proto $nexus_proto;
  proxy_buffering off;
  proxy_read_timeout 1h;
}
location /assets/ { expires 1y; try_files $uri =404; }
location / { try_files $uri /index.html; }
