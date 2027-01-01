# DiskManager Yardımı

## Hızlı başlangıç

- DiskManager sistemle birlikte başlar ve sistem tepsisinde (saatin yanında) çalışır.
- Diskleri kendisi izler: her 5 dakikada bir sorgular ve bir sorun varsa haber verir.
- Durumu görmek veya program penceresini açmak için tepsi simgesine tıklayın.
- Bir diski hemen kontrol etmek için kartındaki **Tam denetim** düğmesine basın.

## Renkler ne anlama gelir

Tepsi simgesi tüm diskler arasındaki en kötü durumu gösterir:

- **Yeşil** — tüm diskler iyi durumda. Kartta: **Her şey yolunda**.
- **Sarı** — bir uyarı var: programı açıp nedenini okuyun. Kartta: **Dikkat gerekiyor**.
- **Kırmızı** — ciddi bir sorun: önemli dosyaları olabildiğince çabuk kopyalayın. Kartta: **Disk arızalanabilir**.
- **Siyah** — disk yanıt vermiyor veya bağlantısı kopuyor: önce kabloyu ve gücü kontrol edin. Kartta: **Denetleyici veya kablo sorunu**.
- **Gri** — henüz veri yok: disk yeni bağlandı veya durumunu bildirmiyor (örneğin bazı USB adaptörlerinde). Kartta: **Veri yok**.

## Tepsi simgesi menüsü

Menüyü açmak için tepsi simgesine sağ tıklayın:

![Tepsi simgesi menüsü](images/tr/tray_menu.png)

- **Durum** — tüm diskler; renkli noktaları (renkler yukarıda açıklanmıştır), modeli ve seri numarasıyla. Her diskin kendi alt menüsü vardır: bağlama denetimi, o diskin tanılaması ve verilerinin kopyalanması.
- **Mod: Otomatik** — geçerli işlem modunu gösterir; tıklandığında otomatik ile elle arasında geçiş yapar.
- **Tüm yapay zeka izinlerini iptal et** — yapay zekâya verdiğiniz tüm izinleri hemen iptal eder. Öğe, etkin izin sayısını gösterir; izin yoksa devre dışıdır.
- **Programı aç** — program penceresini açar.
- **Çıkış** — programı tamamen kapatır; disklerin izlenmesi durur.

Diğer öğeler, programın aynı adlı bölümlerini açar.

Disk listesinin görünümü:

![Tepsi simgesi menüsü](images/tr/tray_status.png)

## Programın bölümleri

- **Genel bakış** — her disk için bir kart: basit sözlerle sonuç, nedeni ve doğru işlemi yapan bir düğme. **Ayrıntılar** SMART değerlerini, grafikleri ve tahmini açar. Bağlı bölümler de görünür: ad, dosya sistemi, dolu ve boş alan.
- **Denetim geçmişi** — tüm disklerin tüm kontrolleri ve işlemleri, filtrelerle. Her kontrolün raporu açılabilir, kopyalanabilir veya kaydedilebilir.
- **Tanılama** — ayrı kontroller: öz test, yüzey, hata günlüğü, kablo ve bağlantı noktası, sahte USB bellek kontrolü.
- **Bakım** — SSD’deki kullanılmayan alanı boşaltma (TRIM), enerji tasarrufu ve gürültü, sektör onarımı, donanım yazılımı, takılan diski yeniden başlatma. **Diski sil…** düğmesi, satıştan önce diski sıfırlarla doldurur: veriler geri getirilemez.
- **Veri kurtarma** — arızalanan diskin kopyası, silinen dosyaları arama, bölüm kurtarma, dosya sistemi kontrolü.
- **Hız testi** — okuma ve yazma hızı ile bu disk türü için normal değerin karşılaştırması. **Hızlı hız grafiği…** yaklaşık bir dakikada tüm diskteki hızı gösterir ve hiçbir şey yazmaz.
- **Ayarlar** — dil, görünüm, yazı tipi boyutu, başlangıç, kontrol sıklığı, yapay zeka erişimi, bileşenler.

## Tam denetim

Disk kartındaki **Tam denetim** düğmesi tam denetimi açar. Kontrol adım adım ilerler: SMART durumu, diskin hata günlüğü, sistem günlüğü, yanıt süresi, kısa öz test ve tahmin. Uzun adımlar ayrıca seçilir: tüm yüzeyi okuma, uzun öz test, hız testi, USB bellek kontrolü.

- Kontrol duraklatılabilir, durdurulabilir ve program yeniden başlatıldıktan sonra bile sürdürülebilir.
- Tek bir adım **Yalnızca bu** düğmesiyle ayrı çalıştırılabilir.
- Kontrol sürerken bilgisayar kendiliğinden uykuya geçmez.
- Sonunda sonucu görürsünüz: **Disk sağlam**, **Uyarılar var**, **Önemli verileri kopyalayın** veya **Denetim tamamlanmadı**.
- **Raporu kaydet** sonucu dosyaya kaydeder, kayıt ise **Denetim geçmişi** bölümünde kalır.
- Rapordaki hız, gecikme ve IOPS tek bir ölçümden alınır; ölçümün adı yanında yazar. **SEQ1M** art arda büyük bloklar, **RND4K** rastgele küçük bloklar demektir; ikincisi her zaman çok daha yavaştır.

## Program ne zaman uyarır

Bildirim şu durumlarda gelir:

- **Genel durum sarı veya kırmızı oldu.** Bildirim değişim anında gelir. Renk değişmediği sürece, başka bir diskte de sorun görülse bile yinelenmez. Tam resmi her zaman **Genel bakış** gösterir.
- **Disk yanıt vermeyi bıraktı.** Program sistem günlüğünde bağlantı hataları buldu veya yanıt alamadı. Simge siyah olur ve program penceresi açılır.
- **Mekanik aşınma hızla artıyor.** Sabit disk 24 saatte 15’ten fazla kez kafaları park etti veya durdu. En çok 6 saatte bir yinelenir. Genellikle **Güç tasarrufu ve gürültü** bölümünde daha yumuşak bir mod yardımcı olur.
- **Yapay zeka izin istiyor**: test veya onarım için (yapay zeka asistanları bölümüne bakın).

Sizi bunaltmamak için bir diskle ilgili aynı uyarı en çok 5 dakikada bir, kritik uyarı ise en çok dakikada bir gelir.

**Nasıl ayarlanır.** Disk durumu uyarılarını **Ayarlar** bölümündeki **Diskte sorun varsa bildir** açar. Denetleyici hatası bildirimleri ve iletim yöntemi aynı yerde, **Uzmanlar için…** düğmesinin arkasındadır.

## Hatalar nasıl sayılır

Disk kendi hata sayaçlarını tutar. Çoğu, diskin ömrü boyunca birikir ve hiç sıfırlanmaz; bu yüzden eski hatalar tek başına endişe nedeni değildir.

**Ana kural: uyarı veren sayının kendisi değil, artışıdır.** Program sayaç değerini diskin seri numarasına göre hatırlar. Değer arttıysa uyarı son artıştan sonra 7 gün kalır. Sayaç 7 gün boyunca değişmezse (örneğin kabloyu değiştirdiyseniz) uyarı kendiliğinden kalkar.

- Program bir diski ilk gördüğünde o anki sayı başlangıç noktası kabul edilir.
- Seri numarası bilinmiyorsa artış denetlenemez ve sıfırdan büyük her sayı sorun sayılır.
- Kararsız sektörler istisnadır: bunlar birikmiş geçmiş değil, şu anki bir sorundur; bu yüzden her zaman uyarı verir.
- Diskin kendisindeki hasar (değiştirilen ve düzeltilemeyen sektörler, ortam hataları) da istisnadır: program sayının artmadığından emin olana kadar durum sarıdır. Sayı artmıyorsa durum yeşildir; 50 ve üzerinde ayrıca eski hasarla ilgili bir not gösterilir. NVMe ortam hataları her sayıda sarı durum verir.

| Değer | Sarı | Kırmızı |
|---|---|---|
| SATA disk sıcaklığı | 45 °C ve üstü | 65 °C ve üstü |
| NVMe sıcaklığı | 70 °C ve üstü | 80 °C ve üstü |
| Değiştirilen sektörler, SATA (artıyor) | 1 ve üstü | 50 ve üstü |
| Kararsız sektörler | — | 1 ve üstü |
| Düzeltilemeyen okuma hataları (artıyor) | — | 1 ve üstü |
| Disk içi aktarım hataları, End-to-End (artıyor) | — | 1 ve üstü |
| Disk zamanında yanıt vermedi (artıyor) | 1 ve üstü | 10 ve üstü |
| Kablo hataları, CRC (artıyor) | 1 ve üstü | hiçbir zaman |
| NVMe aşınması | %85 ve üstü | %98 ve üstü |
| Diğer SSD’lerin aşınması | %80 ve üstü | %95 ve üstü |
| NVMe yedek belleği | sınıra yakın | sınırda veya altında |
| NVMe bütünlük hataları (artıyor) | 1 ve üstü | — |
| Diskin hata günlüğünde kayıt | son 24 çalışma saati içinde | — |
| Öz test veya genel SMART değerlendirmesi | — | başarısız |

Kablo hataları diski hiçbir zaman kırmızı yapmaz: suçlu neredeyse her zaman disk değil, kablo veya konektördür.

## Tahmin nasıl yapılır

Tahmin; arıza riskini, beklenen süreyi ve tahminin güvenini gösterir. Onu yapay zeka değil, programın kuralları hesaplar.

- Her sorun puan ekler: üreticinin sınırının altındaki değer 20, artan kritik sayaç 15, daha az önemli sayaç 5. Sıcaklık, aşınma ve çalışma saatleri de hesaba katılır.
- Puan toplamı düzeyi belirler: **Düşük** — 15’ten az, **Orta** — 15’ten itibaren, **Yüksek** — 40’tan itibaren, **Kritik** — 70’ten itibaren.
- **Uzmanlar için…** düğmesinin arkasındaki **Duyarlılık** listesi hassasiyeti değiştirir: yüksekte sınırlar 10 puan düşer, düşükte 10 puan artar.
- Bu bir olasılıktır, garanti değildir. Disk uyarı vermeden de arızalanabilir, bu yüzden yedek her zaman gerekir.

## Disk arızalanabilirse ne yapmalı

1. **Önemli dosyaları kopyalayın**: başka bir diske veya buluta. En önemli adım budur.
2. Disk takılıyor, tıklıyor veya kayboluyorsa **Veri kurtarma** → **Diskin tamamını kopyala** bölümünü açın: kopyalama sağlam alanlardan başlar.
3. Veriler kopyalanana kadar **diski biçimlendirmeyin ve onarmayın**: bu, arızayı hızlandırır.
4. Bilgisayarı gereksiz yere yeniden başlatmayın: disk bir daha açılmayabilir.
5. Emin değilseniz bu bölümde **Sorun bildir** düğmesine basın ve dosyayı bir uzmana gönderin.

## HDD ile SSD arasındaki fark

- **HDD** — dönen plakalı sabit disk. Daha yavaş, gürültülü, darbeden korkar, mekanik olarak aşınır. Aynı kapasitede daha ucuzdur.
- **SSD** — hareketli parçası olmayan bellek. Daha hızlı, sessiz, sarsıntıdan korkmaz ama yazma ömrü sınırlıdır.
- **NVMe** — en hızlı SSD türü, doğrudan anakarta bağlanır.

Program kontrolleri disk türüne göre seçer: HDD için yüzeyin durumu, SSD için kalan ömür daha önemlidir.

## USB üzerinden bazı bilgiler neden yok

Birçok USB adaptörü diskin öz tanılama verilerini **iletmez** ve program bunları alamaz.

- Bu bir arıza değildir: disk tamamen sağlam olabilir.
- Böyle bir disk listede genellikle gridir.
- Başka bir adaptör veya bağlantı noktası deneyin, kesin kontrol için diski bilgisayarın içine bağlayın.
- Dosya kopyalama ve yüzey kontrolü USB üzerinden genellikle çalışır.

## USB bellekler ve hafıza kartları

USB bellekler kendi sağlık durumunu bildirmez. Bu bir arıza değildir.

- Kartta sağlık değerlendirmesi yerine **Kendi kendine tanılama yok** yazar; ad, etiket, dosya sistemi ve alan da görünür.
- **Ayrıntılar** bölümünde sıcaklık, çalışma saati, tahmin ve SMART değerleri yoktur: USB bellekte bunlar bulunmaz.
- **Tam denetim** denetimi açar. **USB bellek denetimi** gerçek kapasitenin belirtilenle aynı olup olmadığını gösterir.
- Sistem, USB bellekte yer kalmadığı konusunda uyarabilir. Bu normaldir: deneme dosyaları denetimden sonra silinir.
- Hız testi USB belleklerde çalışır.
- **Tam denetim** içinde USB bellek veya kart hız testi yalnızca okur: hiçbir şey yazmaz ve kart dosya yöneticisinde açık olmasa da çalışır. Yazma hızını **Hız testi** bölümü ölçer.
- **Veri yok** kartı, diskin bağlı olduğu ama okunamadığı anlamına gelir: model ve boyut gösterilir.
- Bakım bölümündeki **Diski sil…**, USB belleği veya hafıza kartını sıfırlarla doldurur. Kartın seri numarası yoktur — sihirbaz bunun yerine soldaki listeden disk adını (ör. sdg) yazmanızı ister.
- Kartı çıkardıysanız veya değiştirdiyseniz sihirbazı yeniden açın: yazmadan önce program aynı ortamın hâlâ yerinde olduğunu denetler ve değişmişse reddeder.
- «Ayrıntılar» bölümündeki **Okuyucuyu ve kartı kontrol et** düğmesi, sorunun okuyucuda, temasta yoksa ortamda olduğunu bulur. Kontrol yalnızca okur ve parola ister.
- Kontrol yanıtları: «okuyucu yanıt vermiyor» — okuyucuyu, kabloyu ve bağlantı noktasını kontrol edin; «kart yok veya temas yok» — kartı sonuna kadar takın; «başlatılmıyor» — kartı yeniden takın veya başka bir okuyucu deneyin; «tanınmıyor» — kart kapasitesini bildirmiyor; «ortam okunamıyor» — biçimlendirmeyin, verileri kurtarın; «denetlenen bölgeler okunuyor» — hızlı denetim geçti, ancak kartın tamamına yalnızca «Tam denetim» bakar. İlerleme ve her adımın sonucu ayrıntılarda görünür.
- Sorun okuyucunun kendisindeyse kontrol bunu açıkça söyler ve yanıtlarını gösterir. «Yanlış numarayla yanıt veriyor» kartın değil okuyucunun hatasıdır: **Okuyucu hatasını aş** düğmesi buna rağmen okumayı açar. Okuyucu birkaç saniye ayrılır ve geri gelir; yeniden başlatana kadar içindeki kartlar salt okunurdur. «Okuma sırasında susuyor» — bağlantı noktasını veya okuyucuyu değiştirin. «Farklı okundu» — **Dosyaları kurtar** ile kopyalayın.
- Program, kartı dosya sisteminin işaretinden tanır. Daha önce hata bulunmuşsa bağlandığında bildirim ve kart üzerinde bir satır görünür; yeni temiz bir denetim uyarıyı kaldırır ama hata kaydı geçmişte kalır. Biçimlendirme işareti değiştirir — kart tanınmayabilir; imajla kopyalanan kopya aynı işareti taşır.
- Kart ayrıca yeni kartlar için «Bu kart henüz denetlenmedi» ipucunu ve sistem günlüğünde okuma hataları veya sık USB bağlantı noktası sıfırlamaları varsa «Kart veya okuyucu sorun çıkarıyor» uyarısını gösterir.
- Kartın **Ayrıntılar** bölümünde **Kart okuyucu** bloğu okuyucunun modelini ve yuvalarını gösterir — hangisinde kart var, hangisi boş.
- Kartta ve **Ayrıntılar**'daki **Dosyaları kurtar** düğmesi arızalı karttan dosya kopyalar: kart salt okunur bağlanır, her dosya iki kez okunup karşılaştırılır. Okuyucu takılırsa — duraklatın, çıkarıp yeniden takın; başka kartta devam reddedilir. «Bozuk» dosyanın okunduğu ama okumaların uyuşmadığı demektir; okunamayan yerler geri gelmez — onlar için kalıp çıkarılır.
- **İmaj oluştur** düğmesi tüm hafıza kartını başka bir diskteki tek dosyaya kaydeder: diski listeden seçin, üzerinde hiçbir şey silinmez. Başka bir klasörü **İmaj dosyası…** ile seçebilirsiniz. Kart sistemde açıksa program onu ayırmayı önerir. Bağlı kart okuyucular, boş olsalar bile, özetin altında listelenir.
- Her şey kurtarılamadıysa raporda **Nazik modda yinele** düğmesine basın. Üç seçeneği vardır: küçük parçalar (okuyucu takılıyor), daha çok yineleme (okumalar uyuşmadı) ve okunabilen kısmı saklama (dosya okunamıyor). Yalnızca bozuk ve kurtarılamayan dosyalar yinelenir.
- Kurtarma raporundaki **İmajdan dosya çıkar** düğmesi, önceden alınmış bir imajdan dosyaları çıkarır: önce dosya sistemi kayıtlarıyla — adlar ve klasörler geri gelir, bir onay kutusu silinmişleri de ekler — dosya sisteminin unuttuğunu ise PhotoRec içeriğe göre bulur. «İçeriğe göre» yöntemi ne ad ne klasör bilir: bu dosyalar f0001.jpg olarak gelir. Veriler kurtarılana dek kartı kullanmayın ve biçimlendirmeyin — yeni çekimler silinmişleri ezer. «Hasarlı» — dosya tam okunamadı veya kod çözücü bozulma buldu; bu dosyalar silinmez.


## Zamanlanmış yedekleme

DiskManager zamanlanmış yedek **almaz**. Bunun için denenmiş programlar vardır:

- **[Déjà Dup](https://wiki.gnome.org/Apps/DejaDup)** — dosyalarınızın basit ve otomatik kopyası.
- **[Timeshift](https://github.com/teejee2008/timeshift)** — kötü bir güncellemeden sonra geri dönmek için sistem anlık görüntüleri.

**Veri kurtarma** bölümü başka bir durum içindir: arızalanmaya başlamış diskteki verileri kurtarır. Hedef olarak hangi diskin seçildiğini dikkatle kontrol edin: üzerindeki her şey silinir.

## Sorun bildirme

1. Bu bölümde **Sorun bildir** düğmesine basın ve ZIP arşivinin kaydedileceği yeri seçin.
2. Arşivi [GitHub](https://github.com/solvikit/diskmanager/issues) üzerindeki sorun bildirimine ekleyin.
3. İçinde yalnızca teknik bilgiler vardır: disk durumu, kontrol geçmişi, tahmin ve sistem bilgileri. **Kişisel dosyalar yoktur**, seri numarası gizlenir, ama diskin modeli vardır.

Birden çok disk varsa arşiv seçili diski, seçim yoksa listedeki ilk diski kapsar.

## Basit mod ve uzman modu

- **Basit** — herkese önerilir: anlaşılır metinler ve yalnızca güvenli işlemler.
- **Uzman** — teknik ayrıntılar ve tehlikeli işlemler.

**Nasıl açılır:** **Ayarlar** → **Uzmanlar için…** → **Gelişmiş** → **Uzman modu** → **Aç**. `I KNOW WHAT I AM DOING` ifadesini yazmanız gerekir. Aynı düğme onay istemeden kapatır.

**Neler eklenir:** **Bağımlılıklar ve bilgi tabanı** ve **MCP sunucusu** sekmeleri, dosya sistemi onarımı, diskin donanımsal sıfırlanması ve kontrollerin teknik açıklamaları.

Simge menüsündeki işlem modu anahtarı ayrı çalışır: **Otomatik** modunda program yalnızca izler, tehlikeli işlemler sadece **Elle** modunda kullanılabilir.

## Ayarlar ve bileşenler

- **Dil ve yazı tipi boyutu.** Yeni dil, program yeniden başlatıldıktan sonra geçerli olur.
- **Kontrol sıklığı.** Dakikada birden saatte bire kadar; genellikle 5 dakika yeterlidir.
- **E-posta uyarıları…** Bir disk arızalanmaya başladığında program e-posta gönderir. E-postalar yalnızca program çalışırken gönderilir.
- **Bileşenler.** Bölümün altında hangi programların eksik olduğu ve ne işe yaradıkları görünür. **Kur** düğmesiyle yüklenir.
- Ayarlar `~/.config/diskmanager/config.ini` dosyasında, geçmiş `~/.local/share/diskmanager/` klasöründe saklanır.

## Yapay zeka asistanları: MCP ile bağlanma

Programı MCP protokolünü destekleyen bir yapay zeka asistanına (örneğin Claude, Cursor veya Windsurf) bağlayabilirsiniz. Asistan disk verilerini okuyabilir, basit sözlerle açıklayabilir ve izninizle kontrol başlatabilir. Erişim varsayılan olarak kapalıdır.

**Nasıl bağlanır:**

1. Programda **Ayarlar** → **Yapay zeka erişimi** bölümünü açın ve **Yapay zeka asistanlarının programı kullanmasına izin ver** seçeneğini etkinleştirin.
2. Sunucuyu yapay zeka asistanınızın MCP ayarlarına ekleyin:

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

3. Claude Code için tek komut yeterlidir: `claude mcp add diskmanager -- /opt/diskmanager/bin/diskmanager-mcp`
4. Yapay zeka asistanını yeniden başlatın ve sorun: “Hangi diskler bağlı?”

**Yapay zeka neleri okuyabilir:** disk listesi, SMART değerleri, tahmin, kontrol geçmişi, diskin hata günlüğü ve her değerin zaman içindeki değişimi.

**Gizlilik için önemli.** Programın kendisi disk verilerini internete göndermez. Ancak yapay zeka asistanı disklerin modellerini, seri numaralarını ve değerlerini alır; bulutta çalışıyorsa bu veriler onun sahibine ulaşır. Bu size uymuyorsa yerel yapay zeka kullanın (Ollama bölümü).

## Yapay zeka ile analiz ve tahmin

Asistan bağlandığında gündelik sözlerle sorun. Örnekler:

- “Tüm disklerin durumunu kontrol et ve önce hangisini değiştirmem gerektiğini söyle.”
- “/dev/sda üzerindeki değiştirilen sektörlerin nasıl değiştiğini göster ve artışın hızlanıp hızlanmadığını açıkla.”
- “Son yüzey kontrolünü öncekiyle karşılaştır.”
- “Diskin hata günlüğünü oku: sorun diskte mi, kabloda mı?”
- “SSD aşınmasına ve sıcaklığa göre altı aylık tahmin yap.”
- “Plan yap: bugün neyi, bir ay sonra neyi kontrol etmeliyim?”

**Yararlı bir yanıt almak için:**

- Programın en az birkaç gün çalışmasına izin verin: eğilimler biriken geçmişten çıkar.
- Yapay zekadan sonucunu dayandırdığı değerleri ve tarihleri söylemesini isteyin, programla karşılaştırın.
- Yapay zekanın tahmini bir görüştür. Programın değerlendirmesini değiştirmez; diski değiştirme kararı sizindir.

**Yapay zekanın isteğiyle test ve onarım.** **Yapay zeka erişimi** bölümündeki üç seçenek yapay zekanın işlem istemesine izin verir. Hepsi varsayılan olarak kapalıdır:

- **Yazmayan testler: öz test, yüzey denetimi** — veriler değişmez.
- **Dosya sistemi onarımı ve badblocks testi** — diske yazar, bu yüzden önce kopya alın.
- **Tehlikeli işlemler: sektörleri yeniden yazma ve disk sıfırlama** — verilerin bir bölümü kaybolabilir.

**Nasıl işler:**

1. Yapay zeka ister ve bir pencere açılır: hangi disk, ne yapmak istiyor, ne kadar süreyle ve neden.
2. **İzin ver…** parola sorar, **Kapsamı değiştir** gereksizi çıkarmanızı sağlar. Pencereyi kapatmak reddetmek demektir.
3. Tehlikeli işlemler için ayrı bir onay kutusu ve verilerin kopyası olup olmadığı yanıtı gerekir.
4. Süre dolunca yapay zeka yeni bir şey başlatamaz ama başladığını bitirir. **Tüm yapay zeka izinlerini iptal et** onu da durdurur.

Sistem diskinde yapay zekaya yalnızca öz test izni verilir. Disk biçimlendirme, silme ve kopyalama yapay zeka için hiçbir zaman kullanılamaz.

## Yerel yapay zeka (Ollama)

Deneysel özellik: bilgisayarınızdaki bir model tahmini basit sözlerle açıklar. Veriler ağa çıkmaz. **Riski her zaman programın kuralları değerlendirir**, yapay zekanın metni onu etkilemez.

1. Ollama’yı kurun: `curl -fsSL https://ollama.com/install.sh | sh`
2. Bir model indirin, örneğin: `ollama pull qwen2.5:3b`
3. **Ayarlar** → **Uzmanlar için…** bölümünü açın ve **LLM katmanını aç (açıklama ve öneriler)** seçeneğini etkinleştirin.
4. **Bağlantıyı denetle** düğmesine basın ve isterseniz bir model seçin.

- **Modlar:** **Yalnızca açıklama** veya **Açıklama + öneriler** (öneriler ayrıca işaretlenir).
- **Nerede görünür:** tahmindeki **Yapay zeka açıklaması (deneysel)** bölümünde ve tam denetim raporunun bir satırında.
- Model yalnızca teknik bilgileri alır: disk türü, sıcaklık, bulunan sorunlar. Seri numarası ve dosya yolları iletilmez.
- Ollama kapalıysa veya geç yanıt veriyorsa bölüm gösterilmez.
- Küçük modeller yanılabilir ve bazı dilleri daha az iyi bilir.

## Klavye kısayolları

- **F5** — disklerin durumunu yenile.
- **F1** — yardımı aç.
- **Ctrl + ,** — ayarları aç.

## Sık sorulan sorular

**Program diski görmüyor.** Yeniden bağlayın. Diğer programlarda da yoksa sorun kabloda, bağlantı noktasında veya diskin kendisindedir.

**Yönetici parolası isteniyor.** Bazı kontroller sistem yetkisi gerektirir. İptal ederseniz kontrol başlamaz.

**Hata sayısı çok ama disk yeşil.** Hatalar eskiyse ve artık artmıyorsa böyle olmalıdır. Ayrıntılar sayaçlar bölümünde.

**Program tamamen nasıl kapatılır.** Tepsi simgesine sağ tıklayın → **Çıkış**. Yalnızca pencereyi kapatırsanız izleme sürer.

**Terminalden çalışılabilir mi?** Evet, veri okumak için: `/opt/diskmanager/bin/diskmanager-cli status`. Tüm komutları `--help` gösterir.

## Deneyimliler için: Victoria düzeyinde yöntemler

- **Yüzey denetimi** — gecikme haritasıyla tüm diskin okunması. 150 ms’den yavaş alanlar hâlâ okunur ama zorlukla. Veriler değişmez. Program yavaş ve okunamayan yerleri hatırlar; sonraki denetimin raporu hangilerinin kaldığını, kaybolduğunu veya yeni çıktığını gösterir.
- **Yavaş blokları tazeleme** — yavaş blok okunur ve aynı verilerle geri yazılır; sektörün değiştirilip değiştirilmeyeceğine disk karar verir. Yalnızca USB adaptörsüz HDD için. Program bölümleri kendisi ayırır, sonra yeniden bağlar. Yazdıktan sonra blokları yeniden okur ve harita yeni yanıt süresini gösterir. Önce kopya alın: yazma sırasında elektrik kesilirse blok yok olur.
- **Konumlandırma testi** — kafa sıçramalarıyla okuma. Düzenli 5–15 ms HDD için normaldir, büyük dağılım mekanik aşınmayı gösterir. Veriler değişmez.
- **AAM** — eski “daha sessiz veya daha hızlı” ayarı. 2010 sonrası diskler genellikle yok sayar.
- **HPA ve DCO** — gizli alan ve fabrika kapasite ayarı. Yalnızca görüntüleme: kaldırmak bölümleri bozabilir.
- **Disk parolası (ATA Security)** — yalnızca durum gösterilir: unutulan parola diski sonsuza dek kilitler.

**Programın bilerek yapmadıkları:** denetleyici bağlantı noktalarıyla doğrudan çalışmaz, donanım yazılımının servis tablolarını değiştirmez ve kafaları kapatmaz. Bunun için PC-3000 gibi laboratuvar donanımı gerekir.
