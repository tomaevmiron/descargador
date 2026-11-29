# Descargador

Página personal para bajar el audio o el vídeo de un enlace (YouTube, SoundCloud, X, Instagram, TikTok… todo lo que soporta [yt-dlp](https://github.com/yt-dlp/yt-dlp)) en el formato que elijas, siempre en la máxima calidad disponible.

## Uso
1. Doble clic en **INICIAR.bat** → se abre la página en el navegador (deja la ventana negra abierta mientras la uses).
2. Pega el enlace (botón **Pegar** o Ctrl+V). Aparece el título y la calidad máxima disponible.
3. Pulsa el botón del formato. El archivo llega a la carpeta de Descargas del navegador.

Si una web deja de funcionar, ejecuta **ACTUALIZAR.bat** (actualiza yt-dlp; las webs cambian a menudo).

## Formatos
- **Audio:** MP3 (320 kbps), WAV y AIFF (24 bit, sin pérdida), FLAC y ALAC (sin pérdida), M4A/AAC, OPUS, OGG (Vorbis), WMA.
- **Vídeo:** MP4, MKV, WEBM, MOV, AVI.

Siempre se descarga la mejor pista de vídeo y de audio que ofrece la web. Si el formato elegido admite los códecs originales, se copian sin recodificar (cero pérdida); si no, se convierten con ajustes de calidad máxima (H.264 CRF 15, VP9 CRF 15, audio 320 kbps). MOV y AVI suelen necesitar recodificar los vídeos de YouTube (AV1/VP9), así que tardan más.

## Requisitos
Python 3 con `yt-dlp[default]`, ffmpeg y Node.js (YouTube lo necesita para leer los vídeos). Funciona solo en este PC (escucha en `127.0.0.1:8765`); la copia publicada en GitHub Pages es solo la interfaz y avisa de que hay que abrir INICIAR.bat.
