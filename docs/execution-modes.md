# Güvenli görev yönlendirme ve System Operator

## Doğrulanan eski sorun

Bir geliştirme testinde masaüstünde klasör oluşturmak için 12 gerçek model isteği, 12.228 token ve iki onay harcandı; 423 saniye sonunda görev başarısız oldu. Üç terminal/dosya aracı adımı gerçekte hata verdiği halde başarılı adım olarak kaydedilmişti. Terminal komutunun tamamı `argv[0]` olarak gönderilmişti ve terminal `127` çıkış kodu döndürmüştü. Terminal sonuca rağmen plan durumu `running` kalmıştı.

Veritabanı göçünden önce SQLite backup alındı. Eski kayıtlar silinmedi. Açıkça hata içeren araç sonuçlarının görev durumu `failed` olarak düzeltildi; eski sonucu `original_outcome` alanında ve geçmiş olaylarda korunur. Terminal run planları ve bekleyen alt görevleri tek transaction içinde düzeltildi.

## Router ve çalışma modları

Görev girilirken router, açık ve dar bir doğal dil kalıbından veya yapılandırılmış işlem formundan başlayarak üç yönlendirme yapar:

- **Direct Action**: Klasör oluşturma, dizin listeleme, dosya varlık kontrolü, dosya kopyalama/taşıma, RAM/CPU/GPU ölçümü, işletim sistemi bilgisi ve tek temel aritmetik işlem. Python, modeli çağırmadan System Operator aracına gider. Bir işlem açıkça tanınmazsa Host Assistant otomatik shell komutu üretmez; yapılandırılmış işlem formu veya açık görev tanımı ister.
- **Single Agent**: Basit soru, tek kodlama veya araştırma görevi. Uygun rol doğrudan seçilir; Supervisor tekrar planlama veya görev devri yapmaz. Kod dosyası oluşturma isteğinde gerçek dosya değişikliği kanıtı gerekir.
- **Multi-Agent**: Birden fazla aşamalı iş, uygulama geliştirme, araştırma/test gibi karmaşık görev. Önceki kontrollü Supervisor planı korunur. Kullanıcı görev seçeneklerinden yönlendirmeyi açıkça seçebilir.

Çalışma modu ve yönlendirme bağımsızdır. Varsayılan otomatik seçimde açık bir masaüstü veya mutlak yol hedefi Host Assistant olarak değerlendirilir. İzin verilmiş projeye açık kodlama başvurusu Project Mode olarak yönlendirilebilir. Kapsam belirsiz ve normal AI görevi ise Sandbox kullanılır.

| Mod | Erişim | Komutlar |
|---|---|---|
| Sandbox | Yeni görev workspace'i | Ağsız Docker, önceden tanımlı zararsız okuma komutları otomatik; diğerleri işlem başına onaylı |
| Project Mode | Erişim ve araçlar sayfasında seçilen proje alt dizini | Yalnızca özel `command` izni varsa ağsız Docker ve işlem başına onay. Komut, seçili proje mount'unda dosya yetkisine sahiptir. |
| Host Assistant | Kullanıcının izin verdiği ev alt dizinleri | Yapılandırılmış Python dosya araçları; genel host shell veya root erişimi yok |

İzinler `config/access.yaml` içinde tutulur. Görev başlangıcında kapsamın snapshot'ı alınır; işlem öncesinde mevcut izinle birlikte kontrol edilir. İzin kaldırılırsa önceki görev snapshot'ı tek başına işlemi yetkilendirmez. Masaüstü için başlangıçta yalnızca klasör oluşturma, dizin listeleme ve varlık kontrolü seçili, otomatik onay kapalıdır. Dashboard üzerinden bunlar açıkça otomatik yetkilendirilebilir. Taşıma ve proje dosyası üzerine yazma işlem başına onay ister. Kopya ve taşıma hedefte var olan dosyanın üzerine yazmaz. Host modunda genel dosya yazma ve terminal aracı yoktur.

Path traversal reddedilir. Python dosya araçları dizin bileşenlerini `O_NOFOLLOW` ile dosya tanımlayıcıları üzerinden açar; sembolik bağlantıları izlemez. Home kökünü, sistem dizinleri, gizli kimlik bilgisi yolları ve Local AI çalışma altyapısını izin kapsamına almak engellenir. Proje komutları Docker mount yetkisine dayanır; proje kökü Local AI uygulama dizinini kapsayamaz. Docker içinde ağ kapalı, root yetkisi yok, kaynaklar sınırlandırılmıştır. Host dosya araçlarıyla kopyalama/taşıma normal dosyalarla ve 100 MB sınırıyla çalışır. Dosya işlemleri yerel kullanıcının kendi yetkileriyle yürütülür; kötü amaçlı bir yerel kullanıcının Docker daemon veya proje kaynaklarını değiştirmesine karşı ayrı bir işletim sistemi güvenlik sınırı sağlamaz.

## Onay ve sonuç doğrulama

1. Karar şeması ve `argv` doğrulanır. Program adı ve argümanlar ayrı alanlardır. Birleşik shell işlemi açık `sh -c` gerektirir ve onaylıdır. Bilinmeyen program adı, izole Python imajında ön doğrulamadan geçirilir. Geçersiz program adı için onay açılmaz.
2. Yol ve işlem izni doğrulanır. Dosya hedefi, gerçek dosya tipi ve üzerine yazma durumu kontrol edilir. Yetki hatası sabit hedefe tekrar denenmez.
3. Gerekiyorsa doğrulanmış eylem için onay kaydı açılır; onay sonrasında izin ve parametreler yeniden kontrol edilir.
4. Araç sonucu gerçek çıkış kodu veya Python postcondition ile değerlendirilir. Klasör için `stat` ile dizin olma, kopya için hash ve boyut, taşıma için kaynak kaldırma ve hedef doğrulaması yapılır. Terminal çıkış kodu `0` dışında olduğunda tool status failed olur. Tool success, devam eden task/assignment ve nihai run outcome farklı alanlardır. Başarısız araç sonucu modelin success beyanıyla değişmez. Sonuçta kalmış hata varsa kısmi/engellenmiş sonuç olarak kaydedilir.
5. Onay tamamlandıysa sonucu kalıcıdır; kesintiye uğramış kopya/taşıma veya komut yeniden kendiliğinden yürütülmez. Güvenli tekrar edilebilir klasör oluşturma mevcut dizini doğrular. Terminal run planları, alt adımları ve onayları atomik olarak sonlandırılır.

## Model ve bağlam

Sistem bilgileri host işletim sisteminden, `xdg-user-dir` masaüstü bilgisinden, kullanıcı ve seçili scope'tan oluşturulur. Model yalnızca seçili çalışma alanı ve izinli araçları görür. `/workspace` Docker sanal yolu, dosya araçlarında seçili project/sandbox köküne göre normalize edilir. `''`, `'.'`, `/workspace` ve aynı kökü ifade eden yollar aynı tekrar imzasına çevrilir. Aynı durumdaki liste ve okuma işlemi tek kez yürütülür. Reviewer komut ve yazma araçlarından yalıtılır; plan doğrulaması değişiklik işlerini Reviewer'a atamayı reddeder.

Basit direct görevlerde hiç model çağrısı veya thinking yoktur. Single Agent ve final inceleme çağrılarında düşünme kapalı ve varsayılan 512 token çıkış sınırı; kod üretiminde ayrı uzman token bütçesi; karmaşık Supervisor planında yapılandırılmış plan profili korunur. Kullanıcı açıkça araçsız çalışma istediğinde araç eylemleri JSON şemasından çıkarılır. API isteğinde gönderilen num_predict, think, context ve deneme numarası olaya kaydedilir. Ollama `prompt_eval_count` ve `eval_count` gerçek toplam sayaçları kullanılır. Düşünme/yanıt token ayrımı, akışın ayrı `thinking` ve `content` parçalarından oransal tahmindir ve panelde `~` ile gösterilir; Ollama bu iki kanal için kesin ayrı token sayısı sağlamaz. Yeniden deneme giriş/çıkış sayaçları ayrıca tutulur. Tamamlanmadan iptal edilen akışta son sayaç mevcut olmayabilir. [Ollama Chat API](https://docs.ollama.com/api/chat), [Thinking akışı](https://docs.ollama.com/capabilities/thinking).

## Gerçek doğrulama karşılaştırması

| Ölçüt | Eski gerçek Desktop görevi | Yeni gerçek, ön izinli geçici host dizini |
|---|---:|---:|
| Süre | 423 sn | 0,35 sn (HTTP gönderiminden tamamlanmış durum gözlemine kadar) |
| Model çağrısı | 12 | 0 |
| Token | 12.228 | 0 |
| Kullanıcı onayı | 2 | 0 |
| Sonuç | Başarısız | Klasör oluşturuldu ve doğrulandı |

Test geçici `workspaces/<test-dizini>/new` dizininde gerçek Host Assistant executor ve önceden izin verilmiş `create_directory` aracıyla çalıştı. Test izni hemen kaldırıldı. Aynı özgün Desktop/new promptu gerçek host hedefini buldu, sıfır model çağrısıyla tek onay isteği açtı; kullanıcı dosyalarına istenmeyen değişiklik yapmamak için test onayı iptal edildi. Gerçek Desktop/new, kullanıcı panelde görevi yeniden gönderip onayladığında oluşturulur. RAM ve aritmetik istekleri 0,23/0,19 saniyede sıfır model çağrısıyla tamamlandı; izinsiz `/tmp` isteği onay açmadan engellendi.

### Ek gerçek regresyon testleri

- Gerçek Docker `sh -c local_ai_nonexistent_command` komutu izole test veritabanı içinde 127 ile döndü. Araç, adım ve onay durumu `failed`; modelin sonradan başarı iddiasına rağmen run sonucu `partial` oldu.
- Project Mode gerçek model doğrulamasında ilk denemede model `/workspace/hello.py` sanal yolunu, ikinci denemede `write_file` için eksik `path` alanını üretti. Sanal workspace eşlemesi ve eyleme özgü zorunlu JSON şemaları bunun üzerine geliştirildi. Sonraki testte MiMo iki model çağrısı ve 1.425 toplam tokenla seçili izinli proje içinde `hello.py` oluşturdu; içeriği `print("hello")` olarak doğrulandı. Geçici proje izni kaldırıldı.
- Supervisor plan ve sonuç aşamalarının şemaları ayrı hale getirildi. Son gerçek Multi-Agent regresyon testinde plan başarıyla tamamlandı, alt ajanların işi ve son rapor kaydedildi. Testte model iki işi tekrar paketlemişti; açıkça istenen plan adım sayısı için ayrıca üst sınır algılama eklendi.
- Erişim ve araçlar, yeni görev mod/yönlendirme seçenekleri ve gerçek System Operator görev sonucu Chromium tarayıcıyla test edildi.
- Sandbox otomatik komutlar için ayrıca kullanıcının belirleyeceği tam `argv` eşleşme listesi vardır. Bu izinler yalnızca ağsız görev konteynerinde geçerlidir; shell ve yetki sarmalayıcıları otomatik listede kabul edilmez. Doğrudan izole komut formu `run_command`, kullanıcı açıkça seçtiğinde sandbox veya yetkili proje modunda işlenir. Host modunda genel terminal yine kapalıdır.
