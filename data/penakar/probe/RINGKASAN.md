# Uji coba akses data hkakal3 (versi 2)

- Pos dibuka: 2, dengan stationId: 2

## Log

- GET https://hkakal3.higertech.com/Home/TabelMonitoring -> 200, 82042 byte
- slug di Tabel Monitoring: 4
- jumlah GUID di Tabel Monitoring: 0
- [potongan ajax 0] untuk Upload Manual book--> <script> window.uploadManualBook = () => { $.ajax({ url: '/ManualBook/ShowModalUpload', method: 'GET', success: function (data) { $("#global-content").html(data); $('#modalGlobal').modal('show'); }, error: function (xhr, s
- [potongan ajax 1] > <script> window.uploadManualBook = () => { $.ajax({ url: '/ManualBook/ShowModalUpload', method: 'GET', success: function (data) { $("#global-content").html(data); $('#modalGlobal').modal('show'); }, error: function (xhr, status, error) { 
- [potongan ajax 2]  } }); } window.uploadFileShp = () => { $.ajax({ url: '/ManualBook/ShowModalUploadShp', method: 'GET', success: function (data) { $("#global-content").html(data); $('#modalGlobal').modal('show'); }, error: function (xhr
- [potongan ajax 3]  }); } window.uploadFileShp = () => { $.ajax({ url: '/ManualBook/ShowModalUploadShp', method: 'GET', success: function (data) { $("#global-content").html(data); $('#modalGlobal').modal('show'); }, error: function (xhr, status, error) { 
- slug total: ['arr-table', 'awlr-arr-table', 'awlr-table', 'aws-table', 'pch-mangunang', 'pch-mantewe']
- GET https://hkakal3.higertech.com/Station/Detail/arr-table -> 404, 6847 byte
- GET https://hkakal3.higertech.com/Station/Detail/awlr-arr-table -> 404, 6852 byte
- GET https://hkakal3.higertech.com/Station/Detail/awlr-table -> 404, 6848 byte
- GET https://hkakal3.higertech.com/Station/Detail/aws-table -> 404, 6847 byte
- GET https://hkakal3.higertech.com/Station/Detail/pch-mangunang -> 200, 146786 byte
-   {'slug': 'pch-mangunang', 'stationId': 'd57a9eae-03c7-437b-a4af-9c90522b26ff', 'n_guid': 1, 'deviceId': 'HGT622', 'stationType': 'ARR'}
- GET https://hkakal3.higertech.com/Station/Detail/pch-mantewe -> 200, 146860 byte
-   {'slug': 'pch-mantewe', 'stationId': '25be4a7e-0f14-40c5-bdbe-1b2bd8465f00', 'n_guid': 1, 'deviceId': 'HGT206', 'stationType': 'ARR'}
- POST minute_2026-12-28 -> 200, 288 baris, kunci ['data', 'draw', 'recordsFiltered', 'recordsTotal']
-    kolom: ['battery', 'batteryCapacity', 'batteryVoltage', 'deviceId', 'id', 'rainfall', 'readingAt', 'readingAtUtc']
-    awal: [{"rainfall": 0.0, "readingAtUtc": "2026-12-28T15:55:01Z", "readingAt": "2026-12-28T23:55:01Z", "id": "6b32866bc3c6bf84991e8034", "deviceId": "HGT622", "battery": 11.61, "batteryVoltage": 11.61, "batteryCapacity": 48}, {"rainfall": 0.0, "readingAtUtc": "2026-12-28T15:50:01Z", "readingAt": "2026-12-28T23:50:01Z", "id": "6b328540c3c6bf84991e7dc6", "deviceId": "HGT622", "battery": 11.64, "batteryVoltage": 11.64, "batteryCapacity": 49}]
-    akhir: [{"rainfall": 0.0, "readingAtUtc": "2026-12-27T16:05:00Z", "readingAt": "2026-12-28T00:05:00Z", "id": "6b313734ba33dead5b9cd6e8", "deviceId": "HGT622", "battery": 11.63, "batteryVoltage": 11.63, "batteryCapacity": 49}, {"rainfall": 0.0, "readingAtUtc": "2026-12-27T16:00:00Z", "readingAt": "2026-12-28T00:00:00Z", "id": "6b313618ba33dead5b9cd3e2", "deviceId": "HGT622", "battery": 11.61, "batteryVoltage": 11.61, "batteryCapacity": 48}]
- POST hour_2026-12-28 -> 200, 689 baris, kunci ['data', 'draw', 'recordsFiltered', 'recordsTotal']
-    kolom: ['battery', 'batteryCapacity', 'batteryVoltage', 'deviceId', 'id', 'intensity', 'rainfall', 'readingHour']
-    awal: [{"rainfall": 0.0, "intensity": 0, "readingHour": "2026-12-29T16:00:00Z", "id": "6b33688ea577f9d122e34317", "deviceId": "HGT622", "battery": null, "batteryVoltage": null, "batteryCapacity": null}, {"rainfall": 0.0, "intensity": 0, "readingHour": "2026-12-29T15:00:00Z", "id": "6b335a97aada845efaa002f5", "deviceId": "HGT622", "battery": null, "batteryVoltage": null, "batteryCapacity": null}]
-    akhir: [{"rainfall": 0.0, "intensity": 0, "readingHour": "2026-12-01T01:00:00Z", "id": "6b0dabb0e5ce129c39a143a7", "deviceId": "HGT622", "battery": null, "batteryVoltage": null, "batteryCapacity": null}, {"rainfall": 0.0, "intensity": 0, "readingHour": "2026-12-01T00:00:00Z", "id": "6b0d9d9ce5ce129c39a125c1", "deviceId": "HGT622", "battery": null, "batteryVoltage": null, "batteryCapacity": null}]
- POST day_2026-12-28 -> 200, 323 baris, kunci ['data', 'draw', 'recordsFiltered', 'recordsTotal']
-    kolom: ['battery', 'batteryCapacity', 'batteryVoltage', 'deviceId', 'id', 'intensity', 'rainfall', 'rainfallMax', 'readingDate']
-    awal: [{"rainfall": 10.0, "rainfallMax": null, "intensity": 1, "readingDate": "2026-01-01T00:00:00Z", "id": "695557496fc28badf8162741", "deviceId": "HGT622", "battery": null, "batteryVoltage": null, "batteryCapacity": null}, {"rainfall": 22.5, "rainfallMax": null, "intensity": 2, "readingDate": "2026-01-02T00:00:00Z", "id": "6956a8c46fc28badf84fc015", "deviceId": "HGT622", "battery": null, "batteryVoltage": null, "batteryCapacity": null}]
-    akhir: [{"rainfall": 0.0, "rainfallMax": null, "intensity": 0, "readingDate": "2026-12-28T00:00:00Z", "id": "6b314428e76d7a99a65cb383", "deviceId": "HGT622", "battery": null, "batteryVoltage": null, "batteryCapacity": null}, {"rainfall": 0.0, "rainfallMax": null, "intensity": 0, "readingDate": "2026-12-29T00:00:00Z", "id": "6b3295a0e76d7a99a6c3de2e", "deviceId": "HGT622", "battery": null, "batteryVoltage": null, "batteryCapacity": null}]
- POST day_2026-12 -> 200, 323 baris, kunci ['data', 'draw', 'recordsFiltered', 'recordsTotal']
-    kolom: ['battery', 'batteryCapacity', 'batteryVoltage', 'deviceId', 'id', 'intensity', 'rainfall', 'rainfallMax', 'readingDate']
-    awal: [{"rainfall": 10.0, "rainfallMax": null, "intensity": 1, "readingDate": "2026-01-01T00:00:00Z", "id": "695557496fc28badf8162741", "deviceId": "HGT622", "battery": null, "batteryVoltage": null, "batteryCapacity": null}, {"rainfall": 22.5, "rainfallMax": null, "intensity": 2, "readingDate": "2026-01-02T00:00:00Z", "id": "6956a8c46fc28badf84fc015", "deviceId": "HGT622", "battery": null, "batteryVoltage": null, "batteryCapacity": null}]
-    akhir: [{"rainfall": 0.0, "rainfallMax": null, "intensity": 0, "readingDate": "2026-12-28T00:00:00Z", "id": "6b314428e76d7a99a65cb383", "deviceId": "HGT622", "battery": null, "batteryVoltage": null, "batteryCapacity": null}, {"rainfall": 0.0, "rainfallMax": null, "intensity": 0, "readingDate": "2026-12-29T00:00:00Z", "id": "6b3295a0e76d7a99a6c3de2e", "deviceId": "HGT622", "battery": null, "batteryVoltage": null, "batteryCapacity": null}]
- POST day_2025-01-15 -> 200, 225 baris, kunci ['data', 'draw', 'recordsFiltered', 'recordsTotal']
-    kolom: ['battery', 'batteryCapacity', 'batteryVoltage', 'deviceId', 'id', 'intensity', 'rainfall', 'rainfallMax', 'readingDate']
-    awal: [{"rainfall": 3.0, "rainfallMax": 1.5, "intensity": 0, "readingDate": "2025-01-26T00:00:00Z", "id": "67958334304a016c8931ea53", "deviceId": "HGT622", "battery": null, "batteryVoltage": null, "batteryCapacity": null}, {"rainfall": 0.0, "rainfallMax": 0.0, "intensity": 0, "readingDate": "2025-01-27T00:00:00Z", "id": "6796d389304a016c895cb581", "deviceId": "HGT622", "battery": null, "batteryVoltage": null, "batteryCapacity": null}]
-    akhir: [{"rainfall": 0.0, "rainfallMax": null, "intensity": 0, "readingDate": "2025-12-30T00:00:00Z", "id": "6952b3c36fc28badf8a3228f", "deviceId": "HGT622", "battery": null, "batteryVoltage": null, "batteryCapacity": null}, {"rainfall": 24.5, "rainfallMax": null, "intensity": 2, "readingDate": "2025-12-31T00:00:00Z", "id": "695405a76fc28badf8dc67ee", "deviceId": "HGT622", "battery": null, "batteryVoltage": null, "batteryCapacity": null}]
- POST hour_2025-01-20 -> 200, 260 baris, kunci ['data', 'draw', 'recordsFiltered', 'recordsTotal']
-    kolom: ['battery', 'batteryCapacity', 'batteryVoltage', 'deviceId', 'id', 'intensity', 'rainfall', 'readingHour']
-    awal: [{"rainfall": 0.0, "intensity": 0, "readingHour": "2025-01-31T17:00:00Z", "id": "679c9112288282bb028d8ea1", "deviceId": "HGT622", "battery": null, "batteryVoltage": null, "batteryCapacity": null}, {"rainfall": 0.0, "intensity": 0, "readingHour": "2025-01-31T16:00:00Z", "id": "679c8308288282bb028d7b6d", "deviceId": "HGT622", "battery": null, "batteryVoltage": null, "batteryCapacity": null}]
-    akhir: [{"rainfall": 0.0, "intensity": 0, "readingHour": "2025-01-01T11:00:00Z", "id": "6774afb0f34373a16c332cda", "deviceId": "HGT622", "battery": null, "batteryVoltage": null, "batteryCapacity": null}, {"rainfall": 0.0, "intensity": 0, "readingHour": "2025-01-01T10:00:00Z", "id": "6774a1a2f34373a16c3318fb", "deviceId": "HGT622", "battery": null, "batteryVoltage": null, "batteryCapacity": null}]
