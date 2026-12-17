# ChatGPT (Codex) en Lumi

El backend FastAPI debe ejecutarse con un solo proceso. El asistente comparte la cuenta del administrador entre los dispositivos de Lumi. El proveedor ChatGPT anterior conserva su propia sesión. Codex utiliza los endpoints de ChatGPT especificados para esta integración. Su disponibilidad depende de la cuenta y del servicio.

## Credenciales

En ejecución nativa, instala los requisitos del backend y desbloquea el llavero de la cuenta que ejecuta Lumi (Windows Credential Manager, Keychain o Secret Service). La sesión se cifra con una clave del llavero antes de entrar en la bóveda cifrada de Lumi. La clave opcional de la API se guarda en la bóveda de Lumi.

Para Docker en Linux, prepara una clave persistente en Secret Service y monta una copia temporal en memoria. Este ejemplo supone que el usuario del host tiene UID 1000, igual que el usuario del contenedor, y dispone de secret-tool y openssl. Ejecuta desde la raíz del proyecto con el llavero desbloqueado. Si ya hay una clave, consérvala para descifrar sesiones anteriores.

```bash
set -eu
umask 077
export LUMI_CODEX_KEY_FILE="${XDG_RUNTIME_DIR:?}/lumi-codex"
if ! secret-tool lookup service Lumi account codex >/dev/null; then
  openssl rand -base64 32 | tr '+/' '-_' | secret-tool store --label='Lumi Codex' service Lumi account codex
fi
secret-tool lookup service Lumi account codex > "$LUMI_CODEX_KEY_FILE"
docker compose -f docker-compose.yml -f docker-compose.codex.yml up -d --build
```

Repite el montaje al reiniciar el host. No guardes la clave en el repositorio. Docker reserva el puerto 1455 en la interfaz local mientras esté activo el contenedor. Si está ocupado, Compose muestra el error al iniciar. El servidor HTTP del backend solo escucha durante el login. En ejecución nativa, la comprobación del puerto ocurre al pulsar el botón.

## Prueba manual con cuenta real

1. Abre Admin → Integrations en el host de Lumi. Para un servidor remoto, abre primero un túnel con `ssh -N -L 1455:127.0.0.1:1455 usuario@servidor` desde el equipo del navegador.
2. En ChatGPT (Codex) / OpenAI API pulsa **Iniciar sesión con ChatGPT**. Autoriza antes de cinco minutos. Comprueba la página de cierre y el correo y plan en Lumi. Evita copiar o registrar la URL de retorno.
3. Elige un modelo habilitado para tu cuenta. En Assistant brain selecciona **ChatGPT (Codex)** y pulsa **Test**. El backend acumula los fragmentos SSE y presenta el saludo completo al terminar. En el asistente habitual se conservan las herramientas de Lumi.
4. En Speech recognition selecciona **ChatGPT (Codex)**. En Test speech recognition pulsa Español. Con el motor de voz activo, comprueba que aparece una frase sobre música de salsa y volumen.
5. Pulsa **Cerrar sesión** y comprueba que desaparece el correo. Auto usará la clave de API si está configurada, con facturación independiente. Un fallo durante una petición al plan no reenvía esa petición a la API de pago.

La prueba automatizada en backend/tests/test_codex.py usa el puerto local real, credenciales ficticias, un WAV sintético y respuestas HTTP simuladas.
