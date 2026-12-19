# VIRALIX Cloud Worker (0 EUR)

Procesador de encargos de vídeo de VIRALIX que se ejecuta gratis en GitHub Actions cada 15 minutos (y manualmente desde la pestaña **Actions → viralix-cloud-worker → Run workflow**).

## Única configuración necesaria

Solo hace falta **una clave**:

1. En este repositorio, entra en **Settings → Secrets and variables → Actions**.
2. Pulsa **New repository secret**.
3. Name: `SUPABASE_SERVICE_KEY`
4. Secret: la clave `service_role` del proyecto (Supabase → Project Settings → API Keys).
5. Pulsa **Add secret**.

No hace falta nada más: la dirección del proyecto ya viene puesta en el workflow y no se necesita contraseña de base de datos.

Mientras la clave no esté añadida, el workflow termina en segundos sin hacer nada. Si no hay encargos pendientes, tampoco instala nada (consumo mínimo).
