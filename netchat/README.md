# NETCHAT

## Arrancar (Python 3.8 o superior, sin instalar librerías)
    python server.py
Abre http://localhost:3000. En la misma red: http://IP-DEL-SERVIDOR:3000.

## Publicar en Internet (HTTPS y WSS, válido con CGNAT, sin tocar el router)
Con `cloudflared` instalado y el servidor en marcha:

    cloudflared tunnel --url http://localhost:3000

Comparte la dirección https://….trycloudflare.com que muestra. Es temporal: cambia en cada arranque.
Para una dirección fija, usa un túnel con nombre y tu dominio, o un hosting de Python
(comando de inicio `python server.py`, con disco persistente para conservar `data.json`).
Los invitados solo necesitan el navegador. No expongas el puerto 3000 sin HTTPS.

## Conectar clientes
Crea una sala, pulsa «Invitar» y envía el enlace, el código o el QR.

## Pruebas pendientes
1. Dos equipos en la misma red.
2. PC por Wi-Fi y móvil con datos, usando el enlace HTTPS.
3. Sala privada con contraseña.
4. Apagar y encender el Wi-Fi (reconexión).
5. Enviar un archivo, expulsar y bloquear.

## Límites
- Sin cuentas: la identidad vive en el navegador; quien borre sus datos puede eludir un bloqueo.
- Archivos de 2 MB como máximo; 300 mensajes por sala. Los privados no se guardan.
- No incluye WebRTC/STUN/TURN ni panel de administración global.

En Linux o macOS el comando puede ser `python3 server.py`.
