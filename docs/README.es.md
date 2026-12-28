<p align="center">
  <img src="../resources/diskmanager.svg" width="96" alt="">
</p>

<h1 align="center">DiskManager</h1>

<p align="center"><a href="../README.md">English</a> · <a href="../README.ru.md">Русский</a> · <a href="README.zh-CN.md">简体中文</a> · <b>Español</b> · <a href="README.pt-BR.md">Português</a> · <a href="README.de.md">Deutsch</a> · <a href="README.fr.md">Français</a></p>

<p align="center">
  <a href="https://github.com/solvikit/diskmanager/actions/workflows/ci.yml"><img src="https://github.com/solvikit/diskmanager/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="https://github.com/solvikit/diskmanager/releases/latest"><img src="https://img.shields.io/github/v/release/solvikit/diskmanager" alt="Release"></a>
  <a href="../LICENSE"><img src="https://img.shields.io/badge/license-GPL--3.0--only-blue" alt="License: GPL-3.0-only"></a>
</p>

> **Importante:** DiskManager vigila el estado de los discos. Haga siempre una copia de seguridad antes de usar cualquier función de recuperación. Consulte las [advertencias de riesgo](RISK_WARNINGS.md) (en inglés).

Una aplicación de escritorio para Linux que vigila la salud de sus discos y le avisa antes de que pierda datos. Vive en la bandeja del sistema, lee SMART con herramientas de eficacia probada y explica los resultados con palabras sencillas: qué ocurre, qué se puede pulsar sin riesgo y qué no.

![Resumen](screenshots/es/summary.png)

## Funciones

- **Vigilancia desde la bandeja** — un icono resume el estado de todos los discos y cada disco tiene su menú
- **Comprobación completa** — un solo botón ejecuta todos los pasos y ofrece una conclusión clara y un informe detallado
- **Diagnóstico** — autopruebas SMART, registro de errores, cable y puerto, desgaste del SSD, temperatura
- **Comprobación de superficie** — un mapa de las zonas lentas e ilegibles; el siguiente informe muestra qué ha cambiado
- **Mantenimiento** — TRIM, comprobación de sistemas de archivos, refresco de bloques lentos, borrado del disco antes de venderlo
- **Recuperación de datos** — copia guiada de discos dañados con ddrescue y OpenSuperClone, detección de memorias USB falsas (F3)
- **Prueba de velocidad** — mediciones con fio y un gráfico rápido de lectura de todo el disco
- **Avisos por correo** — un mensaje cuando un disco empieza a fallar (mientras la aplicación está abierta)
- **Acceso para IA (MCP)** — solo con su permiso y por tiempo limitado. La IA nunca puede formatear, borrar ni clonar discos. Consulte [SECURITY.md](../SECURITY.md) (en inglés)
- **15 idiomas** — en la interfaz y en la ayuda integrada

| Diagnóstico | Mantenimiento | Recuperación de datos |
|---|---|---|
| ![Diagnóstico](screenshots/es/diagnostics.png) | ![Mantenimiento](screenshots/es/maintenance.png) | ![Recuperación de datos](screenshots/es/recovery.png) |
| **Historial de pruebas** | **Prueba de velocidad** | **Ajustes** |
| ![Historial de pruebas](screenshots/es/history.png) | ![Prueba de velocidad](screenshots/es/speedtest.png) | ![Ajustes](screenshots/es/settings.png) |

## Instalación

Necesita Debian 12, Ubuntu 24.04 o posterior (o una distribución basada en ellas).

1. Descargue `diskmanager_<version>_all.deb` de la [última versión](https://github.com/solvikit/diskmanager/releases/latest).
2. Haga doble clic en el archivo: la instalación se abrirá en su gestor de paquetes.
3. Confirme. La aplicación aparecerá en el menú y se iniciará con el sistema.

O en un terminal, desde la carpeta de descargas:

```bash
sha256sum -c diskmanager_*_all.deb.sha256   # opcional: necesita el archivo .sha256 de la misma versión
sudo apt install ./diskmanager_*_all.deb
```

Las actualizaciones se instalan igual, encima de la versión anterior. Para desinstalar: `sudo apt remove diskmanager`.

**Otras distribuciones:** en Arch, Fedora o NixOS, ejecute la aplicación desde el código fuente (más abajo). Se agradecen aportaciones de `PKGBUILD` o `.spec`.

## Ejecutar desde el código fuente

Instale primero los [requisitos del sistema](../CONTRIBUTING.md#running-from-source) (en inglés). CI comprueba Ubuntu 24.04 con Python 3.12; se requiere Python 3.11 o posterior.

```bash
git clone https://github.com/solvikit/diskmanager.git
cd diskmanager
python3 -m venv venv && venv/bin/pip install -r requirements.txt   # una sola vez
venv/bin/python3 main.py
```

Al ejecutar desde el código fuente, instale una vez el programa auxiliar que lee SMART: `scripts/setup_pkexec_helper_policy.sh`. El paquete `.deb` lo instala automáticamente.

## Seguridad

- **No ejecute la aplicación como root.** Pedirá la contraseña de administrador cuando haga falta.
- **Haga una copia de seguridad** antes de cualquier operación de recuperación.
- **El modo automático solo lee**: no escribe nada en los discos.
- **Las operaciones peligrosas piden varias confirmaciones.**

## Ayuda y comentarios

- [Guía del usuario](../resources/help/es.md) (en español)
- ¿Ha encontrado un error o tiene una idea? [Abra una incidencia](https://github.com/solvikit/diskmanager/issues/new/choose), en inglés o en ruso.
- ¿Ha encontrado una vulnerabilidad? [Avísenos en privado](https://github.com/solvikit/diskmanager/security/advisories/new).
- Más documentación, herramientas utilizadas y sus autores: [README en inglés](../README.md).
- ¿Un error en la traducción? [Ayúdenos a mejorarla](../CONTRIBUTING.md).

## Licencia

DiskManager es software libre bajo **GPL-3.0-only** y se distribuye **sin ninguna garantía**. Texto completo en [LICENSE](../LICENSE).
