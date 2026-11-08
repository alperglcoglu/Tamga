# AD5941 platform paketi

- `docs/ad5940-5941.pdf` — AD5940/AD5941 datasheet Rev. G (repoda, `in_repo: true`).
- `headers/ad5940.h` — ADI ad5940lib header'ı. Lisansı yeniden dağıtıma izin vermediği için repoda
  **yoktur** (`in_repo: false`). Klonladıktan sonra
  <https://github.com/analogdevicesinc/ad5940lib> deposundaki `ad5940.h` dosyasını bu klasöre koyun;
  `platform.yaml` dosyanın sha256'sını tutar, `tamga platform check` farklı bir sürümü hata olarak
  bildirir.
- Header yokken `tamga platform init` header kaydını ve ondan gelen blokları/komut kodlarını korur
  (uyarı verir); register veritabanı ve `exact` kapsama ise header konunca oluşur.
