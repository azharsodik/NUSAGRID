"""Jalankan NUSAGRID dari folder proyek: python run_nusagrid.py"""

if __name__ == "__main__":
    import multiprocessing

    multiprocessing.freeze_support()  # build beku: anak proses kapasitas tampung tidak menjalankan aplikasi lagi

    from nusagrid.app import main

    raise SystemExit(main())
