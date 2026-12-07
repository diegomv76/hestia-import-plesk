# Hestia Import Plesk

**Migrador de backups de Plesk Obsidian hacia HestiaCP.**

`hestia-import-plesk` es una herramienta desarrollada en Python para facilitar la migración de sitios alojados en Plesk hacia servidores HestiaCP, utilizando los backups generados por Plesk como fuente de información y archivos.

El objetivo es automatizar la migración de los principales componentes de una suscripción, evitando tener que realizar manualmente la extracción, creación de recursos e importación de información.

## Características

Actualmente permite migrar:

- **Sitios web:** archivos, directorios, permisos y fechas.
- **Bases de datos:** extracción de dumps SQL, creación de bases y usuarios, importación y validación.
- **Cuentas de correo:** creación de dominios de correo, buzones e importación de sus mensajes y carpetas Maildir.
- **Autodetección:** dominio, usuario del sistema de Plesk y usuario principal de base de datos.
- **Dry-run:** permite analizar la migración sin realizar modificaciones en HestiaCP.
- **Global Pre-flight:** verifica los componentes antes de comenzar la migración.
- **Validación:** compara los datos migrados con el contenido del backup.

## Componentes y alcance

| Componente | Estado | Descripción |
|---|---|---|
| WEB | Implementado | Migración de archivos del sitio |
| DATABASE | Implementado | Bases de datos y usuarios |
| MAIL | Implementado | Buzones y mensajes |
| DNS | No implementado | Solo inventario; no modifica zonas |
| SSL | Fuera de alcance | No migra certificados |
| CRON | Fuera de alcance | No migra tareas programadas |

**Importante:** los servidores DNS y sus zonas se administran externamente. El importador no modifica la configuración DNS de HestiaCP.

## Requisitos

### Servidor de destino

- HestiaCP instalado y operativo.
- Acceso administrativo mediante `sudo`.
- MariaDB/MySQL operativo.
- Servicio web y servicio de correo configurados.
- Espacio en disco suficiente para los archivos, bases de datos y correos.
- Usuario de destino previamente creado en HestiaCP.

### Equipo de trabajo

- Python 3.
- Git.
- Zstandard (`zstd`).
- TAR.
- Acceso al backup de Plesk.
- Conectividad con el servidor HestiaCP.

## Instalación

Clonar el repositorio:

```bash
git clone https://github.com/diegomv76/hestia-import-plesk.git
```

Ingresar al directorio:

```bash
cd hestia-import-plesk
```

Crear un entorno virtual:

```bash
python3 -m venv .venv
```

Activarlo:

```bash
source .venv/bin/activate
```

Instalar el proyecto en modo desarrollo:

```bash
pip install -e .
```

## Preparación de HestiaCP

Antes de ejecutar el importador, es necesario crear el usuario de destino en HestiaCP.

El nombre debe coincidir con el usuario de sistema (`sysuser`) identificado en el backup de Plesk.

Por ejemplo, si el backup contiene:

```xml
<sysuser name="proar" />
```

Crear el usuario en Hestia:

```bash
sudo /usr/local/hestia/bin/v-add-user proar 'CONTRASEÑA' 'correo@dominio.com'
```

**No es necesario crear previamente el dominio web, las bases de datos ni las cuentas de correo.** El importador se encarga de crear esos recursos.

## Estructura del backup de Plesk

El importador trabaja sobre el directorio raíz del backup generado por Plesk.

Ejemplo:

```text
proar/
├── backup_action-log_XXXX.tzst
├── backup_info_XXXX.xml
└── domains/
    └── pro-art.com.ar/
        ├── backup_conf_XXXX.tzst
        ├── backup_domainmail_XXXX.tzst
        ├── backup_user-data_XXXX.tzst
        ├── backup_info_XXXX.xml
        └── databases/
            └── proar_st_1/
                └── backup_sqldump_XXXX.tzst
```

Los archivos de backup comprimidos con Zstandard y TAR son inspeccionados y procesados por el importador.

## Uso

### 1. Analizar el backup (DRY-RUN)

Antes de realizar una migración, se recomienda ejecutar el análisis:

```bash
sudo -E env PYTHONPATH=src .venv/bin/python \
  -m hestia_import_plesk.cli \
  --backup /ruta/al/backup
```

El modo DRY-RUN permite:

- Identificar el dominio.
- Detectar el usuario de destino.
- Identificar las bases de datos.
- Detectar el usuario principal de cada base de datos.
- Analizar los archivos del sitio web.
- Inspeccionar las cuentas de correo.
- Comprobar conflictos en HestiaCP.
- Mostrar el resultado esperado sin realizar modificaciones.

### 2. Ejecutar la migración completa

Una vez revisado el resultado del DRY-RUN:

```bash
sudo -E env PYTHONPATH=src .venv/bin/python \
  -m hestia_import_plesk.cli \
  --backup /ruta/al/backup \
  --execute
```

El importador intenta detectar automáticamente:

- Dominio de origen.
- Usuario del sistema de Plesk.
- Usuario principal de base de datos, cuando puede identificarlo desde `wp-config.php`.

No es necesario indicar estos datos manualmente cuando pueden autodetectarse.

## Opciones disponibles

| Parámetro | Descripción |
|---|---|
| `--backup` | Directorio raíz del backup de Plesk. Obligatorio. |
| `--user` | Usuario de destino en Hestia. Si se omite, se autodetecta. |
| `--domain` | Dominio que se desea migrar. Si se omite, se autodetecta cuando existe un único dominio. |
| `--database` | Permite seleccionar una base de datos específica. |
| `--primary-db-user` | Permite indicar manualmente el usuario principal de una base de datos. |
| `--web` | Ejecuta únicamente la migración web. |
| `--mail` | Ejecuta únicamente la migración de correo. |
| `--execute` | Ejecuta efectivamente la migración. Sin este parámetro se utiliza DRY-RUN. |

Si el backup contiene múltiples dominios, es necesario indicar `--domain` explícitamente.

### Ejemplos

Migración completa:

```bash
sudo -E env PYTHONPATH=src .venv/bin/python \
  -m hestia_import_plesk.cli \
  --backup /home/gorgory/proar \
  --execute
```

Migrar solamente el sitio web:

```bash
sudo -E env PYTHONPATH=src .venv/bin/python \
  -m hestia_import_plesk.cli \
  --backup /home/gorgory/proar \
  --web \
  --execute
```

Migrar solamente el correo:

```bash
sudo -E env PYTHONPATH=src .venv/bin/python \
  -m hestia_import_plesk.cli \
  --backup /home/gorgory/proar \
  --mail \
  --execute
```

Migrar una base de datos específica:

```bash
sudo -E env PYTHONPATH=src .venv/bin/python \
  -m hestia_import_plesk.cli \
  --backup /home/gorgory/proar \
  --database proar_st \
  --primary-db-user proar_wp \
  --execute
```

## Proceso de migración

Cuando se ejecuta una migración completa, el proceso sigue esta secuencia:

```text
             BACKUP PLESK
                  |
                  v
          INVENTARIO PLESK
                  |
                  v
          AUTODETECCIÓN
                  |
                  v
           GLOBAL PRE-FLIGHT
                  |
           +------+------+
           |      |      |
           v      v      v
          WEB    DB     MAIL
           |      |      |
           v      v      v
        VALIDACIÓN DE COMPONENTES
                  |
                  v
          MIGRACIÓN COMPLETADA
```

### WEB

- Identifica el directorio raíz real del sitio mediante la información del backup.
- Inspecciona el contenido del archivo comprimido.
- Extrae los archivos hacia el directorio correspondiente de Hestia.
- Adapta propietario y grupo a la estructura de HestiaCP.
- Conserva permisos y fechas cuando corresponde.
- Verifica cantidad de archivos, directorios y bytes migrados.

Destino:

```text
/home/USUARIO/web/DOMINIO/public_html/
```

### DATABASE

- Identifica las bases de datos disponibles.
- Localiza los dumps SQL dentro del backup.
- Extrae el contenido SQL.
- Crea la base de datos en Hestia.
- Crea el usuario principal y los usuarios secundarios.
- Configura los permisos correspondientes.
- Importa el dump.
- Comprueba la existencia de tablas, usuarios y permisos.

Hestia agrega automáticamente el prefijo del usuario al nombre de las bases de datos y usuarios.

Ejemplo:

```text
Usuario Hestia: proar

Base de origen: proar_st

Base destino: proar_proar_st

Usuario principal: proar_proar_wp
```

### MAIL

- Identifica las cuentas de correo habilitadas.
- Crea el dominio de correo en Hestia si no existe.
- Crea los buzones.
- Importa los mensajes y carpetas Maildir.
- Ajusta la propiedad de los archivos para el sistema de correo de Hestia.
- Valida cantidad de archivos, bytes y mensajes por buzón.

## Validaciones

El importador realiza comprobaciones para verificar que la información se haya migrado correctamente.

Ejemplo de validación web:

```text
EXPECTED        ACTUAL
19351           19351 entradas
2920            2920 directorios
16431           16431 archivos
0               0 symlinks
332721949       332721949 bytes

WEB VALIDATION: OK
```

Ejemplo de validación de base de datos:

```text
Database exists: OK
Users and grants: OK
Tables: 76
Validation: OK
```

Ejemplo de validación de correo:

```text
admin    files=257/257    messages=254 OK
andrea   files=10323/10323 messages=9842 OK
camila   files=693/693    messages=691 OK
```

La migración se considera validada cuando los controles correspondientes a cada componente terminan correctamente.

## Consideraciones importantes

- El usuario de destino debe existir previamente en HestiaCP.
- El usuario Hestia se autodetecta a partir del `sysuser` del backup de Plesk.
- Si existen varios dominios en el backup, debe indicarse `--domain`.
- La autodetección del usuario principal de base de datos utiliza `wp-config.php` cuando corresponde. Si no puede determinarlo, debe indicarse `--primary-db-user`.
- Los usuarios y contraseñas de las bases de datos se generan durante la migración. El importador no modifica automáticamente los archivos de configuración de las aplicaciones, por ejemplo `wp-config.php`.
- Las contraseñas de los buzones generadas durante la migración se muestran en la salida del programa. Deben guardarse de forma segura y comunicarse a los usuarios correspondientes.
- DNS no se modifica.
- SSL no se migra.
- Las tareas CRON no se migran.
- Se recomienda conservar el backup original hasta completar las pruebas funcionales.
- El GLOBAL PRE-FLIGHT comprueba los componentes antes de iniciar la ejecución, pero no constituye una transacción global que revierta automáticamente todos los componentes ya migrados si uno posterior falla.

## Estructura del proyecto

```text
hestia-import-plesk/
├── src/
│   └── hestia_import_plesk/
│       ├── cli.py
│       ├── hestia/
│       │   ├── __init__.py
│       │   └── client.py
│       ├── migration/
│       │   ├── __init__.py
│       │   ├── database.py
│       │   ├── mail.py
│       │   └── web.py
│       └── plesk/
│           ├── __init__.py
│           ├── inventory.py
│           └── parser.py
├── .gitignore
└── README.md
```

## Prueba de migración realizada

Se realizó una prueba completa con un backup real de Plesk Obsidian 18.0.79.10 hacia HestiaCP.

Resultado:

| Componente | Resultado |
|---|---|
| Web | 19.351 entradas validadas |
| Base de datos | 76 tablas importadas y validadas |
| Correo | 7 buzones migrados |
| Archivos de correo | 14.043 |
| Bytes de correo | 2.412.188.569 |
| Global Pre-flight | OK |
| Validación final | OK |

La prueba completó satisfactoriamente la migración de WEB, DATABASE y MAIL.

## Estado del proyecto

**Primera versión funcional (MVP).**

El importador ya permite realizar una migración completa de los componentes implementados, con autodetección, pre-flight y validaciones.

El desarrollo continúa orientado a mejorar la compatibilidad con diferentes configuraciones de Plesk, reforzar la recuperación ante errores y ampliar las pruebas con distintos tipos de backups.

## Repositorio

GitHub: https://github.com/diegomv76/hestia-import-plesk

## Autor

**Diego Maximiliano Vallone**

Proyecto desarrollado en Python para facilitar migraciones de servicios de hosting desde Plesk hacia HestiaCP.
