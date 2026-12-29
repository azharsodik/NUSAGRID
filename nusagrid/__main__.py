if __name__ == "__main__":
    import multiprocessing

    multiprocessing.freeze_support()  # build beku: anak proses kapasitas tampung tidak menjalankan aplikasi lagi

    from .app import main

    raise SystemExit(main())
