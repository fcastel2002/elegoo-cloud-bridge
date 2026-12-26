"""Everything the plugin says to the user, in the languages it speaks."""

TEXTS = {
    # Sending a file
    "preparing": ("Preparing the file", "Preparando el archivo"),
    "uploading": ("Uploading to Elegoo's cloud", "Subiendo a la nube de Elegoo"),
    "sending": ("The printer is downloading the file", "La impresora está descargando el archivo"),
    "choosing": ("Choose the filament to print with", "Elegí con qué filamento imprimir"),
    "choosing_plain": ("Ready to print", "Listo para imprimir"),
    "starting": ("Starting the print", "Iniciando la impresión"),
    "done": ("The file is on the printer", "El archivo ya está en la impresora"),
    "done_print": ("Print started", "Impresión iniciada"),
    "failed": ("Not sent", "No se pudo enviar"),
    "failed_print": ("The print did not start", "La impresión no se inició"),
    "cancelled": ("Cancelled", "Cancelado"),
    # Why it failed
    "sign_in_first": ("Sign in to your Elegoo account in OrcaSlicer's Device tab first.",
                      "Primero iniciá sesión con tu cuenta de Elegoo en la pestaña Device (Dispositivo) de OrcaSlicer."),
    "only_gcode": ("The printer only accepts .gcode files.", "La impresora solo acepta archivos .gcode."),
    "already_sending": ("Another file is being sent: {name}", "Ya se está enviando otro archivo: {name}"),
    "file_too_big": ("The file is over 500 MB and does not fit on the printer.",
                     "El archivo pesa más de 500 MB y no entra en la impresora."),
    "printer_busy": ("The printer is busy. Try again when it is idle.",
                     "La impresora está ocupada. Probá de nuevo cuando esté libre."),
    "printer_refused": ("The printer refused the file (error {code}).", "La impresora rechazó el archivo (error {code})."),
    "print_refused": ("The file is on the printer, but it refused to print it (error {code}).",
                      "El archivo está en la impresora, pero se negó a imprimirlo (error {code})."),
    "download_failed": ("The printer could not download the file. Check its free space and its internet connection.",
                        "La impresora no pudo descargar el archivo. Revisá su espacio libre y su conexión a internet."),
    "download_stalled": ("The printer stopped downloading the file.", "La impresora dejó de descargar el archivo."),
    "no_filament": ("The file is on the printer, but CANVAS has no filament loaded.",
                    "El archivo está en la impresora, pero el CANVAS no tiene filamento cargado."),
    "no_filament_info": ("The file is on the printer, but it did not say which filaments the file uses. "
                         "Start it from the file list.",
                         "El archivo está en la impresora, pero no informó qué filamentos usa. "
                         "Inicialo desde la lista de archivos."),
    "no_choice": ("The file is on the printer. Nobody confirmed the print, so it was not started.",
                  "El archivo está en la impresora. Nadie confirmó la impresión, así que no se inició."),
    "nothing_to_choose": ("There is no print waiting.", "No hay ninguna impresión esperando."),
    "choose_all": ("Choose a slot for every filament.", "Elegí una ranura para cada filamento."),
    "cloud_failed": ("Elegoo's cloud failed: {detail}", "Falló la nube de Elegoo: {detail}"),
    "not_allowed": ("OrcaSlicer blocked the upload. Accept its permission prompt and send the file again.",
                    "OrcaSlicer bloqueó la subida. Aceptá el permiso que te pide y volvé a enviar el archivo."),
    # The connection
    "kicked": ("Another Elegoo app (such as ElegooSlicer) took over the connection to the printer.",
               "Otra app de Elegoo (por ejemplo, ElegooSlicer) tomó la conexión con la impresora."),
    "printer_offline": ("The printer is off or has no internet connection.",
                        "La impresora está apagada o sin conexión a internet."),
    "no_answer": ("The printer is not answering.", "La impresora no responde."),
    "answer_too_long": ("The printer's answer was cut off.", "La respuesta de la impresora llegó cortada."),
    "no_page": ("Connecting to Elegoo's cloud…", "Conectando con la nube de Elegoo…"),
    "no_link": ("Cannot connect to Elegoo's cloud. Retrying…", "No se puede conectar con la nube de Elegoo. Reintentando…"),
    "no_cloud": ("Elegoo's cloud is not answering. Retrying…", "La nube de Elegoo no responde. Reintentando…"),
    "no_printer": ("This Elegoo account has no printer. Add it in the Elegoo Matrix app on your phone.",
                   "Esta cuenta de Elegoo no tiene ninguna impresora. Agregala en la app Elegoo Matrix del celular."),
    # Buttons and settings
    "reconnect": ("Use it here", "Usarla acá"),
    "cancel": ("Cancel", "Cancelar"),
    "close": ("Close", "Cerrar"),
    "print": ("Print", "Imprimir"),
    "settings": ("Elegoo Cloud", "Elegoo Cloud"),
    "printer": ("Printer", "Impresora"),
    "when_printing": ("With “Upload and Print”", "Al usar «Upload and Print»"),
    "bed_leveling": ("Level the bed first", "Nivelar la cama antes"),
    "timelapse": ("Record a time-lapse", "Grabar timelapse"),
    "always_ask": ("Always ask before printing", "Preguntar siempre antes de imprimir"),
    "plate": ("Build plate", "Placa"),
    "plate_a": ("Textured (side A)", "Texturada (lado A)"),
    "plate_b": ("Smooth (side B)", "Lisa (lado B)"),
    "sign_out": ("Sign out", "Cerrar sesión"),
    "account": ("Account", "Cuenta"),
    "choose_slot": ("Choose a slot", "Elegí una ranura"),
    "slot": ("Slot", "Ranura"),
    # In OrcaSlicer
    "set_up": ("Use Elegoo's cloud with the printer preset “{preset}”?\n\nThis sets its host to this plugin and clears the LAN "
               "access code, which is not used in this mode. Nothing else changes. Save the preset to keep it.",
               "¿Usar la nube de Elegoo con el perfil de impresora «{preset}»?\n\nEsto apunta su host a este plugin y vacía el "
               "código de acceso LAN, que en este modo no se usa. No cambia nada más. Guardá el perfil para conservarlo."),
    "set_up_done": ("Ready. Save the preset “{preset}”, open the Device tab and sign in to your Elegoo account.",
                    "Listo. Guardá el perfil «{preset}», abrí la pestaña Device (Dispositivo) e iniciá sesión con tu cuenta de "
                    "Elegoo."),
    "set_up_cancelled": ("Nothing was changed.", "No se cambió nada."),
    "port_taken": ("Another program, or another OrcaSlicer window, is using port {port}, which this plugin needs.",
                   "Otro programa, u otra ventana de OrcaSlicer, está usando el puerto {port}, que este plugin necesita."),
    "look_at_device": ("Open the Device tab.", "Abrí la pestaña Device (Dispositivo)."),
    # Pages
    "no_download": ("Files cannot be downloaded from the printer through Elegoo's cloud.",
                    "La nube de Elegoo no permite descargar archivos desde la impresora."),
    "page_changed": ("This version of OrcaSlicer has a different Elegoo page, which the plugin cannot adapt yet.",
                     "Esta versión de OrcaSlicer trae otra página de Elegoo y el plugin todavía no sabe adaptarla."),
    "sign_in_down": ("Elegoo's sign-in page cannot be loaded. Check your internet connection and reload.",
                     "No se puede cargar la página de inicio de sesión de Elegoo. Revisá tu conexión y recargá."),
}
LANGUAGES = ("en", "es")


def language_of(user_agent: str, accept_language: str = "") -> str:
    """OrcaSlicer puts its language in the user agent of its web views."""
    _, found, rest = user_agent.partition("BBL-Language/")
    return "es" if (rest if found else accept_language).lower().startswith("es") else "en"


def say(language: str, key: str, **values) -> str:
    return TEXTS[key][LANGUAGES.index(language)].format(**values)
