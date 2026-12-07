"""Módulo B · Productos: catálogo, precios e histórico (y, más adelante, descubrimiento y bandeja).

Los productos y sus precios viven en SQLite (productos.db, en la carpeta de datos). El resto de la app los
ve como «vigilantes» de tipo product (catalogo.as_watches), así la revisión, el panel y Telegram los tratan
igual que antes.
"""
