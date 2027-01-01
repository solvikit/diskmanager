# Ayuda de DiskManager

## Inicio rápido

- DiskManager arranca con el sistema y vive en la bandeja del sistema (junto al reloj).
- Vigila los discos por sí mismo: los consulta cada 5 minutos y avisa si algo va mal.
- Haga clic en el icono de la bandeja para ver el estado o abrir la ventana del programa.
- Para comprobar un disco ahora mismo, pulse **Comprobación completa** en su tarjeta.

## Qué significan los colores

El icono de la bandeja muestra el peor estado de todos los discos:

- **Verde** — todos los discos están bien. En la tarjeta: **Todo bien**.
- **Amarillo** — hay un aviso: abra el programa y lea el motivo. En la tarjeta: **Requiere atención**.
- **Rojo** — un problema grave: copie los archivos importantes cuanto antes. En la tarjeta: **El disco puede fallar**.
- **Negro** — el disco no responde o se corta la conexión: revise primero el cable y la alimentación. En la tarjeta: **Problema con el controlador o el cable**.
- **Gris** — aún no hay datos del disco: se acaba de conectar o no informa de su estado (por ejemplo, con algunos adaptadores USB). En la tarjeta: **Sin datos**.

## Menú del icono de la bandeja

Haga clic con el botón derecho en el icono de la bandeja para abrir el menú:

![Menú del icono de la bandeja](images/es/tray_menu.png)

- **Estado** — todos los discos con puntos de color (los colores se describen arriba), modelo y número de serie. Cada disco tiene su propio submenú: comprobación de montaje, diagnóstico y copia de datos de ese disco.
- **Modo: Auto** — muestra el modo de operación actual; un clic lo cambia entre automático y manual.
- **Revocar todos los permisos de la IA** — anula de inmediato todo lo que ha permitido a la IA. La opción muestra el número de permisos activos; si no hay ninguno, está inactiva.
- **Abrir la aplicación** — abre la ventana del programa.
- **Salir** — cierra el programa por completo; se detiene la vigilancia de los discos.

Las demás opciones abren las secciones del programa con el mismo nombre.

Así se ve la lista de discos en **Estado**:

![Menú del icono de la bandeja](images/es/tray_status.png)

## Secciones del programa

- **Resumen** — una tarjeta por disco: el veredicto en palabras sencillas, el motivo y un botón con la acción adecuada. **Detalles** abre los valores SMART, los gráficos y el pronóstico. También muestra las particiones montadas: nombre, sistema de archivos, espacio usado y libre.
- **Historial de pruebas** — todas las comprobaciones y acciones de todos los discos, con filtros. El informe de cualquier comprobación se puede abrir, copiar o guardar.
- **Diagnóstico** — comprobaciones por separado: autotest, superficie, registro de errores, cable y puerto, detección de memorias USB falsas.
- **Mantenimiento** — liberación del espacio sin usar del SSD (TRIM), ahorro de energía y ruido, reparación de sectores, firmware, reinicio de un disco bloqueado. El botón **Borrar disco…** llena el disco de ceros antes de venderlo: los datos no se podrán recuperar.
- **Recuperación de datos** — copia de un disco que falla, búsqueda de archivos borrados, recuperación de particiones, comprobación del sistema de archivos.
- **Prueba de velocidad** — velocidad de lectura y escritura comparada con lo normal para ese tipo de disco. **Gráfico rápido de velocidad…** muestra en un minuto aproximadamente la velocidad en todo el disco y no escribe nada.
- **Ajustes** — idioma, aspecto, tamaño de letra, arranque, frecuencia de comprobación, acceso de la IA, componentes.

## Comprobación completa

El botón **Comprobación completa** de la tarjeta abre la comprobación completa. Avanza por pasos: estado SMART, registro de errores del disco, registro del sistema, tiempo de respuesta, autotest corto y pronóstico. Los pasos largos se eligen aparte: lectura de toda la superficie, autotest largo, prueba de velocidad, comprobación de la memoria USB.

- La comprobación se puede pausar, detener y continuar más tarde, incluso después de reiniciar el programa.
- Un solo paso se puede ejecutar aparte con el botón **Solo este**.
- Durante la comprobación el equipo no se suspende solo.
- Al final verá el resultado: **Disco en buen estado**, **Hay observaciones**, **Copie sus datos importantes** o **Comprobación sin terminar**.
- **Guardar el informe** guarda el resultado en un archivo y el registro queda en **Historial de pruebas**.
- La velocidad, la latencia y las IOPS del informe proceden de una sola prueba, cuyo nombre aparece al lado. **SEQ1M** son bloques grandes seguidos; **RND4K**, bloques pequeños al azar, siempre mucho más lentos.

## Cuándo avisa el programa

Recibirá una notificación en estos casos:

- **El estado general ha pasado a amarillo o rojo.** La notificación llega en el momento del cambio. Mientras el color no cambie, no se repite, aunque otro disco también tenga observaciones. La imagen completa está siempre en **Resumen**.
- **Un disco ha dejado de responder.** El programa ha encontrado errores de conexión en el registro del sistema o no ha recibido respuesta. El icono se vuelve negro y se abre la ventana del programa.
- **El desgaste mecánico crece deprisa.** Un disco duro ha aparcado los cabezales o se ha detenido más de 15 veces en 24 horas. Se repite como máximo cada 6 horas. Suele ayudar un modo más suave en **Ahorro de energía y ruido**.
- **Una IA pide permiso** para una prueba o reparación (vea la sección sobre asistentes de IA).

Para no molestar, el mismo aviso sobre un disco llega como máximo una vez cada 5 minutos, y uno crítico como máximo una vez por minuto.

**Cómo configurarlo.** Los avisos sobre el estado de los discos se activan con **Avisar si algo va mal con un disco** en **Ajustes**. Los avisos de errores del controlador y la forma de entrega están en el mismo lugar, tras el botón **Para especialistas…**.

## Cómo se cuentan los errores

El disco lleva sus propios contadores de errores. La mayoría se acumulan durante toda la vida del disco y nunca se ponen a cero, así que los errores antiguos no son por sí solos motivo de alarma.

**La regla principal: alarma el crecimiento, no el número.** El programa recuerda el valor del contador por el número de serie del disco. Si ha crecido, el aviso se mantiene 7 días después del último aumento. Si el contador lleva 7 días quieto (por ejemplo, porque cambió el cable), el aviso desaparece solo.

- La primera vez que el programa ve un disco, el número actual se toma como punto de partida.
- Si no se conoce el número de serie, no se puede comprobar el crecimiento y cualquier número mayor que cero se considera un problema.
- Los sectores inestables son una excepción: no son historia acumulada, sino un problema de ahora mismo, así que siempre alarman.
- El daño del propio disco (sectores reemplazados e incorregibles, errores del soporte) también es una excepción: mientras el programa no compruebe que la cifra no crece, el estado es amarillo. Si no crece, el estado es verde, y con 50 o más aparece una nota sobre daños antiguos. Los errores de soporte NVMe dan amarillo con cualquier cifra.

| Valor | Amarillo | Rojo |
|---|---|---|
| Temperatura de disco SATA | desde 45 °C | desde 65 °C |
| Temperatura de NVMe | desde 70 °C | desde 80 °C |
| Sectores sustituidos, SATA (en aumento) | desde 1 | desde 50 |
| Sectores inestables | — | desde 1 |
| Errores de lectura incorregibles (en aumento) | — | desde 1 |
| Errores de transferencia dentro del disco, End-to-End (en aumento) | — | desde 1 |
| El disco no respondió a tiempo (en aumento) | desde 1 | desde 10 |
| Errores de cable, CRC (en aumento) | desde 1 | nunca |
| Desgaste de NVMe | desde 85 % | desde 98 % |
| Desgaste de otros SSD | desde 80 % | desde 95 % |
| Memoria de reserva de NVMe | cerca del límite | en el límite o por debajo |
| Errores de integridad de NVMe (en aumento) | desde 1 | — |
| Entrada en el registro de errores del disco | en las últimas 24 horas de uso | — |
| Autotest o valoración general SMART | — | no superados |

Los errores de cable nunca ponen un disco en rojo: casi siempre la culpa es del cable o del conector, no del disco.

## Cómo se hace el pronóstico

El pronóstico muestra el riesgo de fallo, el tiempo que se espera que dure y la seguridad de la estimación. Lo calculan las reglas del programa, no una IA.

- Cada problema suma puntos: un valor por debajo del límite del fabricante, 20; un contador crítico que crece, 15; uno menos importante, 5. También cuentan la temperatura, el desgaste y las horas de uso.
- La suma da el nivel: **Bajo** — menos de 15, **Medio** — desde 15, **Alto** — desde 40, **Crítico** — desde 70.
- La lista **Sensibilidad**, tras el botón **Para especialistas…**, cambia la exigencia: en alta los límites bajan 10 puntos y en baja suben 10.
- Es una probabilidad, no una garantía. Un disco puede fallar sin avisar, así que siempre necesita una copia de seguridad.

## Qué hacer si un disco puede fallar

1. **Copie los archivos importantes** a otro disco o a la nube. Es lo principal.
2. Si el disco se bloquea, hace clic o desaparece, abra **Recuperación de datos** → **Copiar el disco completo**: la copia empieza por las zonas sanas.
3. **No formatee ni repare el disco** hasta haber copiado los datos: eso acelera el fallo.
4. No reinicie el equipo sin necesidad: puede que el disco no vuelva a arrancar.
5. Si tiene dudas, pulse **Informar de un problema** en esta sección y envíe el archivo a un especialista.

## En qué se diferencia un HDD de un SSD

- **HDD** — disco duro con platos giratorios. Más lento, hace ruido, teme los golpes y sufre desgaste mecánico. Más barato a igual capacidad.
- **SSD** — memoria sin partes móviles. Más rápido, silencioso, no teme las sacudidas, pero admite un número limitado de escrituras.
- **NVMe** — el tipo de SSD más rápido, conectado directamente a la placa.

El programa elige las comprobaciones según el tipo de disco: en un HDD importa más la superficie y en un SSD la vida restante.

## Por qué faltan datos por USB

Muchos adaptadores USB **no transmiten** los datos de autodiagnóstico del disco y el programa no puede obtenerlos.

- No es una avería: el disco puede estar completamente sano.
- En la lista, ese disco suele aparecer en gris.
- Pruebe otro adaptador o puerto y, para una comprobación exacta, conecte el disco dentro del equipo.
- La copia de archivos y la comprobación de la superficie suelen funcionar por USB.

## Memorias USB y tarjetas de memoria

Las memorias USB no informan de su estado de salud. No es una avería.

- En lugar de un veredicto, la tarjeta dice **Sin autodiagnóstico**; también muestra nombre, etiqueta, sistema de archivos y espacio.
- En **Detalles** no hay temperatura, horas de uso, pronóstico ni valores SMART: una memoria USB no los tiene.
- **Comprobación completa** abre la comprobación. La **Prueba de la memoria USB** muestra si la capacidad real coincide con la declarada.
- El sistema puede avisar de que a la memoria USB le queda poco espacio. Es normal: los archivos de prueba se eliminan al terminar.
- La prueba de velocidad funciona con memorias USB.
- En **Comprobación completa**, la prueba de velocidad de una memoria USB o tarjeta solo la lee: no escribe nada y funciona aunque la tarjeta no esté abierta en el gestor de archivos. La velocidad de escritura se mide en la sección **Prueba de velocidad**.
- Una tarjeta **Sin datos** significa que el disco está conectado pero no se pudo leer: se muestran el modelo y el tamaño.
- **Borrar disco…** en Mantenimiento rellena una memoria USB o una tarjeta con ceros. La tarjeta no tiene número de serie — el asistente pide en su lugar escribir el nombre del disco (por ejemplo, sdg) de la lista de la izquierda.
- Si quitó o cambió la tarjeta, vuelva a abrir el asistente: antes de escribir, el programa comprueba que sigue el mismo medio en su sitio y lo rechaza si cambió.
- El botón **Comprobar lector y tarjeta** en «Detalles» averigua qué falla: el lector, el contacto o el propio medio. La comprobación solo lee y pide la contraseña.
- Respuestas de la comprobación: «el lector no responde» — revise el lector, el cable y el puerto; «no hay tarjeta o no hay contacto» — inserte la tarjeta hasta el fondo; «no se inicializa» — vuelva a insertarla o use otro lector; «no se reconoce» — la tarjeta no informa de su capacidad; «el medio no se puede leer» — no lo formatee, recupere los datos; «las zonas comprobadas se leen»: la comprobación rápida ha pasado, pero solo «Comprobación completa» revisa toda la tarjeta. El progreso y el resultado de cada paso se ven en los detalles.
- Si el culpable es el propio lector, la comprobación lo dice y muestra sus respuestas. «Responde con un número equivocado» es un fallo del lector, no de la tarjeta: el botón **Evitar el error del lector** activa la lectura a pesar de él. El lector se desconecta unos segundos y vuelve; hasta reiniciar, sus tarjetas son de solo lectura. «Se queda mudo al leer»: cambie de puerto o de lector. «Se leyó de forma distinta»: copie con **Rescatar archivos**.
- El programa reconoce una tarjeta por la marca de su sistema de archivos. Si antes se encontraron errores, al conectarla aparecen una notificación y una línea en la tarjeta; una nueva comprobación correcta retira el aviso, pero el registro del error permanece en el historial. Al formatear cambia la marca — puede que la tarjeta no se reconozca; una copia clonada por imagen conserva la misma marca.
- La tarjeta también indica «Esta tarjeta aún no se ha comprobado» para una tarjeta nueva y avisa «La tarjeta o el lector fallan» ante errores de lectura o reinicios frecuentes del puerto USB en el registro del sistema.
- En los **Detalles** de la tarjeta, el bloque **Lector de tarjetas** muestra el modelo del lector y sus ranuras: cuál tiene tarjeta y cuál está vacía.
- El botón **Rescatar archivos** de la tarjeta y de **Detalles** copia archivos de una tarjeta enferma: se monta en solo lectura, cada archivo se lee dos veces y se compara. Si el lector se cuelga — pausa, desconéctelo y vuelva a conectarlo; en otra tarjeta la continuación se rechaza. «Dañado» significa que el archivo se leyó pero las lecturas difirieron; lo ilegible no se puede recuperar — para eso se crea una imagen.
- El botón **Crear imagen** guarda toda la tarjeta de memoria en un solo archivo en otro disco: elija el disco en la lista, no se borra nada en él. Con **Archivo de imagen…** puede elegir otra carpeta. Si la tarjeta está abierta en el sistema, el programa ofrece desmontarla. Los lectores conectados, incluso vacíos, aparecen al final del resumen.
- Si no se rescató todo, pulse **Repetir en modo suave** en el informe. Tiene tres opciones: bloques pequeños (el lector se cuelga), más repeticiones (las lecturas difirieron) y conservar la parte legible (el archivo no se lee). Solo se repiten los archivos dañados y no rescatados.
- El botón **Extraer archivos de la imagen** del informe de rescate extrae los archivos de una imagen ya creada: primero por los registros del sistema de archivos — así vuelven nombres y carpetas, una casilla añade también los borrados — y lo que el sistema de archivos olvidó lo encuentra PhotoRec por contenido. El método «por contenido» no conoce ni nombres ni carpetas: esos archivos llegan como f0001.jpg. Hasta rescatar los datos, no use la tarjeta ni la formatee — las nuevas tomas sobrescriben las fotos borradas. «Dañado» — el archivo no se leyó completo o el decodificador encontró daños; esos archivos no se borran.


## Copias de seguridad programadas

DiskManager **no hace** copias de seguridad programadas. Para eso hay programas probados:

- **[Déjà Dup](https://wiki.gnome.org/Apps/DejaDup)** — copia automática y sencilla de sus archivos.
- **[Timeshift](https://github.com/teejee2008/timeshift)** — instantáneas del sistema para volver atrás tras una mala actualización.

La sección **Recuperación de datos** es para otro caso: salva los datos de un disco que ya está fallando. Compruebe bien qué disco ha elegido como destino: se borrará todo su contenido.

## Informar de un problema

1. Pulse **Informar de un problema** en esta sección y elija dónde guardar el archivo ZIP.
2. Adjunte el archivo a un informe de problema en [GitHub](https://github.com/solvikit/diskmanager/issues).
3. Solo contiene información técnica: estado del disco, historial, pronóstico y datos del sistema. **No hay archivos personales**, y el número de serie está oculto, pero sí figura el modelo del disco.

Si hay varios discos, el archivo incluye el seleccionado y, si no hay ninguno seleccionado, el primero de la lista.

## Modos sencillo y experto

- **Sencillo** — recomendado para todos: textos claros y solo acciones seguras.
- **Experto** — detalles técnicos y operaciones peligrosas.

**Cómo activarlo:** **Ajustes** → **Para especialistas…** → **Avanzado** → **Modo experto** → **Activar**. Tendrá que escribir la frase `I KNOW WHAT I AM DOING`. Se desactiva con el mismo botón, sin confirmación.

**Qué aparece:** las pestañas **Dependencias y base de conocimientos** y **Servidor MCP**, la reparación del sistema de archivos, el reinicio por hardware del disco y las descripciones técnicas.

Aparte funciona el selector de modo de operaciones del menú del icono: en modo **Auto** el programa solo observa y las acciones peligrosas solo están disponibles en modo **Manual**.

## Configuración y componentes

- **Idioma y tamaño de letra.** El nuevo idioma se aplica al reiniciar el programa.
- **Frecuencia de comprobación.** De una vez por minuto a una vez por hora; normalmente bastan 5 minutos.
- **Avisos por correo…** El programa envía un correo cuando un disco empieza a fallar. Los correos solo se envían mientras está en marcha.
- **Componentes.** En la parte inferior se ve qué programas faltan y para qué sirven. Se instalan con el botón **Instalar**.
- La configuración se guarda en `~/.config/diskmanager/config.ini` y el historial en `~/.local/share/diskmanager/`.

## Asistentes de IA: conexión por MCP

Puede conectar el programa a un asistente de IA compatible con el protocolo MCP (por ejemplo, Claude, Cursor o Windsurf). Podrá leer los datos de los discos, explicarlos en palabras sencillas y, con su permiso, iniciar comprobaciones. El acceso está desactivado de forma predeterminada.

**Cómo conectarlo:**

1. En el programa abra **Ajustes** → **Acceso de la IA** y active **Permitir que los asistentes de IA usen el programa**.
2. Añada el servidor a la configuración MCP de su asistente de IA:

```
{
  "mcpServers": {
    "diskmanager": {
      "command": "/opt/diskmanager/bin/diskmanager-mcp",
      "args": ["--transport", "stdio"]
    }
  }
}
```

3. Para Claude Code basta con una orden: `claude mcp add diskmanager -- /opt/diskmanager/bin/diskmanager-mcp`
4. Reinicie el asistente de IA y pregunte: «¿Qué discos hay conectados?»

**Qué puede leer la IA:** la lista de discos, los valores SMART, el pronóstico, el historial, el registro de errores del disco y la evolución de cualquier valor.

**Importante sobre la privacidad.** El programa no envía por sí mismo datos de los discos a internet. Pero el asistente de IA recibe los modelos, números de serie y valores de los discos y, si funciona en la nube, esos datos llegan a su propietario. Si no le conviene, use una IA local (sección sobre Ollama).

## Análisis y pronóstico con IA

Con el asistente conectado, pregunte con palabras normales. Ejemplos:

- «Revisa el estado de todos los discos y dime cuál debo cambiar primero».
- «Muestra cómo han cambiado los sectores sustituidos de /dev/sda y explica si el crecimiento se acelera».
- «Compara la última comprobación de la superficie con la anterior».
- «Lee el registro de errores: ¿el problema está en el disco o en el cable?»
- «Haz un pronóstico a seis meses según el desgaste del SSD y la temperatura».
- «Haz un plan: qué comprobar hoy y qué dentro de un mes».

**Cómo obtener una respuesta útil:**

- Deje que el programa funcione al menos unos días: las tendencias se construyen con el historial acumulado.
- Pida a la IA que nombre los valores y las fechas en que se basa y compárelos con el programa.
- El pronóstico de la IA es una opinión. No cambia la valoración del programa y la decisión de cambiar el disco es suya.

**Pruebas y reparación a petición de la IA.** Tres opciones de **Acceso de la IA** permiten a la IA pedir acciones. Todas están desactivadas de forma predeterminada:

- **Pruebas sin escritura: autoprueba, comprobación de superficie** — los datos no cambian.
- **Reparación del sistema de archivos y prueba badblocks** — escribe en el disco, así que haga antes una copia.
- **Acciones peligrosas: reescribir sectores y reiniciar el disco** — se puede perder una parte de los datos.

**Cómo funciona:**

1. La IA lo pide y aparece una ventana: qué disco, qué quiere hacer, durante cuánto tiempo y para qué.
2. **Permitir…** pide la contraseña y **Cambiar el alcance** permite quitar lo que sobra. Cerrar la ventana equivale a rechazar.
3. Las acciones peligrosas exigen una casilla aparte y responder si hay copia de los datos.
4. Al terminar el plazo la IA no puede empezar nada nuevo, pero lo ya iniciado se completa. **Revocar todos los permisos de la IA** detiene también eso.

En el disco del sistema la IA solo puede hacer el autotest. Formatear, borrar y copiar discos nunca está disponible para la IA.

## IA local (Ollama)

Función experimental: un modelo en su equipo explica el pronóstico en palabras sencillas. Los datos no salen a la red. **El riesgo lo calculan siempre las reglas del programa** y el texto de la IA no influye.

1. Instale Ollama: `curl -fsSL https://ollama.com/install.sh | sh`
2. Descargue un modelo, por ejemplo: `ollama pull qwen2.5:3b`
3. Abra **Ajustes** → **Para especialistas…** y active **Activar la capa LLM (explicaciones y recomendaciones)**.
4. Pulse **Comprobar la conexión** y, si quiere, elija un modelo.

- **Modos:** **Solo explicaciones** o **Explicaciones + recomendaciones** (los consejos se marcan aparte).
- **Dónde se ve:** en el bloque **Explicación de la IA (experimental)** del pronóstico y en una línea del informe de la comprobación completa.
- El modelo solo recibe datos técnicos: tipo de disco, temperatura, problemas encontrados. No se le pasan el número de serie ni las rutas de archivos.
- Si Ollama está apagado o tarda en responder, el bloque simplemente no aparece.
- Los modelos pequeños pueden equivocarse y dominar peor algunos idiomas.

## Atajos de teclado

- **F5** — actualizar el estado de los discos.
- **F1** — abrir la ayuda.
- **Ctrl + ,** — abrir la configuración.

## Preguntas frecuentes

**El programa no ve un disco.** Vuelva a conectarlo. Si tampoco aparece en otros programas, el problema está en el cable, el puerto o el propio disco.

**Se pide la contraseña de administrador.** Algunas comprobaciones necesitan permisos del sistema. Si cancela, la comprobación simplemente no empieza.

**Hay muchos errores, pero el disco está en verde.** Es lo correcto si los errores son antiguos y ya no aumentan. Más información en la sección sobre los contadores.

**Cómo cerrar el programa por completo.** Clic derecho en el icono de la bandeja → **Salir**. Si solo cierra la ventana, la vigilancia sigue funcionando.

**¿Se puede trabajar desde la terminal?** Sí, para leer datos: `/opt/diskmanager/bin/diskmanager-cli status`. Todas las órdenes se ven con `--help`.

## Para expertos: técnicas al nivel de Victoria

- **Comprobación de superficie** — lectura de todo el disco con un mapa de retardos. Las zonas de más de 150 ms aún se leen, pero con dificultad. Los datos no cambian. El programa recuerda las zonas lentas e ilegibles, y el informe de la siguiente comprobación muestra cuáles siguen, han desaparecido o son nuevas.
- **Refrescar los bloques lentos** — un bloque lento se lee y se vuelve a escribir con los mismos datos, y el propio disco decide si sustituye el sector. Solo para HDD sin adaptador USB. El programa desmonta las particiones y después las vuelve a montar. Tras escribir, vuelve a leer los bloques y el mapa muestra el nuevo tiempo de respuesta. Haga antes una copia: un corte de luz durante la escritura destruye el bloque.
- **Prueba de posicionamiento** — lecturas con saltos de los cabezales. Entre 5 y 15 ms constantes es normal en un HDD; una gran dispersión indica desgaste mecánico. Los datos no cambian.
- **AAM** — un ajuste antiguo de «más silencioso o más rápido». Los discos posteriores a 2010 suelen ignorarlo.
- **HPA y DCO** — zona oculta y ajuste de capacidad de fábrica. Solo consulta: quitarlos puede dañar las particiones.
- **Contraseña del disco (ATA Security)** — solo se muestra el estado: una contraseña olvidada bloquea el disco para siempre.

**Lo que el programa no hace a propósito:** no trabaja directamente con los puertos del controlador, no cambia las tablas de servicio del firmware y no desactiva cabezales. Para eso hacen falta equipos de laboratorio como PC-3000.
