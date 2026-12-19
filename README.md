# VIRALIX Cloud Worker (0 EUR)

Procesador de encargos de vídeo de VIRALIX que se ejecuta gratis en GitHub Actions cada 15 minutos (y manualmente desde la pestaña **Actions → viralix-cloud-worker → Run workflow**).

## Única configuración necesaria

Solo hace falta **un secreto**:

1. En este repositorio, entra en **Settings → Secrets and variables → Actions**.
2. Pulsa **New repository secret**.
3. Name: `VIRALIX_WORKER_TOKEN`
4. Secret: el token bearer del puente `viralix-worker-bridge` (no uses la clave `service_role`).
5. Pulsa **Add secret**.

La URL del puente ya viene puesta en el workflow (`VIRALIX_BRIDGE_URL`). El worker reclama encargos, monta el MP4 en CPU, lo sube a `viralix-privado` y cierra la fila en un solo `--once`.

Si falta `VIRALIX_WORKER_TOKEN`, el workflow termina con un error claro. Si no hay encargos pendientes, no instala FFmpeg ni el modelo de voz (consumo mínimo).
