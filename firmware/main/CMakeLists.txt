idf_component_register(
    SRCS "main.c" "can_bus.c"
    INCLUDE_DIRS "."
    REQUIRES esp_driver_twai esp_driver_gpio esp_driver_uart esp_timer
)
