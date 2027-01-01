# Pomoc DiskManager

## Szybki start

- DiskManager uruchamia się razem z systemem i działa w zasobniku systemowym (obok zegara).
- Sam pilnuje dysków: odpytuje je co 5 minut i informuje, gdy coś jest nie tak.
- Kliknij ikonę w zasobniku, aby zobaczyć stan lub otworzyć okno programu.
- Aby sprawdzić dysk od razu, naciśnij **Pełne sprawdzenie** na jego karcie.

## Co oznaczają kolory

Ikona w zasobniku pokazuje najgorszy stan spośród wszystkich dysków:

- **Zielony** — wszystkie dyski są w porządku. Na karcie: **Wszystko dobrze**.
- **Żółty** — jest ostrzeżenie: otwórz program i przeczytaj przyczynę. Na karcie: **Wymaga uwagi**.
- **Czerwony** — poważny problem: jak najszybciej skopiuj ważne pliki. Na karcie: **Dysk może ulec awarii**.
- **Czarny** — dysk nie odpowiada lub połączenie się zrywa: najpierw sprawdź kabel i zasilanie. Na karcie: **Problem kontrolera lub kabla**.
- **Szary** — nie ma jeszcze danych: dysk właśnie podłączono albo nie podaje swojego stanu (na przykład przez niektóre przejściówki USB). Na karcie: **Brak danych**.

## Menu ikony w zasobniku

Kliknij ikonę w zasobniku prawym przyciskiem myszy, aby otworzyć menu:

![Menu ikony w zasobniku](images/pl/tray_menu.png)

- **Stan** — wszystkie dyski z kolorowymi kropkami (kolory opisano powyżej), modelem i numerem seryjnym. Każdy dysk ma własne podmenu: sprawdzenie montowania, diagnostyka i kopiowanie danych tego dysku.
- **Tryb: Auto** — pokazuje bieżący tryb operacji; kliknięcie przełącza go między automatycznym a ręcznym.
- **Cofnij wszystkie zezwolenia AI** — natychmiast cofa wszystko, na co pozwolono AI. Pozycja pokazuje liczbę aktywnych zezwoleń; jeśli ich nie ma, jest nieaktywna.
- **Otwórz program** — otwiera okno programu.
- **Zakończ** — całkowicie zamyka program; monitorowanie dysków ustaje.

Pozostałe pozycje otwierają sekcje programu o tych samych nazwach.

Tak wygląda lista dysków w pozycji **Stan**:

![Menu ikony w zasobniku](images/pl/tray_status.png)

## Sekcje programu

- **Przegląd** — karta każdego dysku: ocena prostymi słowami, przyczyna i przycisk z właściwym działaniem. **Szczegóły** otwiera wskaźniki SMART, wykresy i prognozę. Widać tam też zamontowane partycje: nazwę, system plików, zajęte i wolne miejsce.
- **Historia sprawdzeń** — wszystkie kontrole i działania dla wszystkich dysków, z filtrami. Raport każdej kontroli można otworzyć, skopiować lub zapisać.
- **Diagnostyka** — osobne kontrole: autotest, powierzchnia, dziennik błędów, kabel i port, wykrywanie podrobionych pendrive’ów.
- **Konserwacja** — zwalnianie nieużywanego miejsca SSD (TRIM), oszczędzanie energii i hałas, naprawa sektorów, oprogramowanie układowe, restart zawieszonego dysku. Przycisk **Wymaż dysk…** wypełnia dysk zerami przed sprzedażą: danych nie da się odzyskać.
- **Odzyskiwanie danych** — kopia psującego się dysku, szukanie usuniętych plików, odzyskiwanie partycji, sprawdzanie systemu plików.
- **Test szybkości** — szybkość odczytu i zapisu w porównaniu z normą dla tego typu dysku. **Szybki wykres prędkości…** w około minutę pokazuje prędkość na całym dysku i niczego nie zapisuje.
- **Ustawienia** — język, wygląd, rozmiar czcionki, uruchamianie, częstotliwość kontroli, dostęp AI, składniki.

## Pełne sprawdzenie

Przycisk **Pełne sprawdzenie** na karcie dysku otwiera pełne sprawdzenie. Przebiega ono krokami: stan SMART, dziennik błędów dysku, dziennik systemowy, czas odpowiedzi, krótki autotest i prognoza. Długie kroki wybiera się osobno: odczyt całej powierzchni, długi autotest, test szybkości, kontrola pendrive’a.

- Kontrolę można wstrzymać, zatrzymać i dokończyć później, nawet po ponownym uruchomieniu programu.
- Pojedynczy krok można uruchomić osobno przyciskiem **Tylko ten**.
- W czasie kontroli komputer sam się nie uśpi.
- Na końcu widać wynik: **Dysk sprawny**, **Są uwagi**, **Skopiuj ważne dane** lub **Sprawdzanie niedokończone**.
- **Zapisz raport** zapisuje wynik do pliku, a wpis pozostaje w sekcji **Historia sprawdzeń**.
- Szybkość, opóźnienie i IOPS w raporcie pochodzą z jednego testu, którego nazwa stoi obok. **SEQ1M** to duże bloki po kolei, **RND4K** to małe bloki w losowych miejscach, zawsze dużo wolniejsze.

## Kiedy program ostrzega

Powiadomienie przychodzi w tych przypadkach:

- **Ogólny stan zmienił się na żółty lub czerwony.** Powiadomienie przychodzi w chwili zmiany. Dopóki kolor się nie zmieni, program go nie powtarza, nawet jeśli uwaga pojawi się przy kolejnym dysku. Pełny obraz zawsze pokazuje **Przegląd**.
- **Dysk przestał odpowiadać.** Program znalazł w dzienniku systemowym błędy połączenia z dyskiem albo nie doczekał się odpowiedzi. Ikona robi się czarna i otwiera się okno programu.
- **Szybko rośnie zużycie mechaniki.** Dysk twardy zaparkował głowice lub zatrzymał się ponad 15 razy w ciągu 24 godzin. Powtórka najwyżej co 6 godzin. Zwykle pomaga łagodniejszy tryb w bloku **Oszczędzanie energii i hałas**.
- **AI prosi o zgodę** na test lub naprawę (zobacz sekcję o asystentach AI).

Aby powiadomienia nie męczyły, to samo ostrzeżenie o dysku przychodzi najwyżej raz na 5 minut, a krytyczne najwyżej raz na minutę.

**Jak to ustawić.** Ostrzeżenia o stanie dysków włącza pozycja **Powiadom, jeśli dysk ma problem** w sekcji **Ustawienia**. Powiadomienia o błędach kontrolera i sposób dostarczania są w tym samym miejscu, pod przyciskiem **Dla specjalistów…**.

## Jak liczone są błędy

Dysk sam prowadzi liczniki błędów. Większość sumuje się przez całe życie dysku i nigdy się nie zeruje, dlatego stare błędy same w sobie nie są powodem do niepokoju.

**Główna zasada: niepokoi wzrost, a nie sama liczba.** Program zapamiętuje stan licznika według numeru seryjnego dysku. Jeśli wzrósł, ostrzeżenie utrzymuje się 7 dni od ostatniego wzrostu. Jeśli licznik stoi przez 7 dni (na przykład po wymianie kabla), ostrzeżenie znika samo.

- Przy pierwszym kontakcie z dyskiem bieżąca liczba staje się punktem odniesienia.
- Jeśli numer seryjny jest nieznany, wzrostu nie da się sprawdzić i każda liczba większa od zera jest traktowana jako problem.
- Niestabilne sektory są wyjątkiem: to nie nagromadzona historia, lecz problem w tej chwili, dlatego zawsze wywołują alarm.
- Wyjątkiem są też uszkodzenia samego dysku (sektory zastąpione i niekorygowalne, błędy nośnika): dopóki program nie upewni się, że liczba nie rośnie, stan jest żółty. Jeśli nie rośnie, stan jest zielony, a od 50 pojawia się uwaga o starych uszkodzeniach. Błędy nośnika NVMe dają stan żółty przy dowolnej liczbie.

| Wskaźnik | Żółty | Czerwony |
|---|---|---|
| Temperatura dysku SATA | od 45 °C | od 65 °C |
| Temperatura NVMe | od 70 °C | od 80 °C |
| Zastąpione sektory, SATA (rosną) | od 1 | od 50 |
| Niestabilne sektory | — | od 1 |
| Niekorygowalne błędy odczytu (rosną) | — | od 1 |
| Błędy przesyłania wewnątrz dysku, End-to-End (rosną) | — | od 1 |
| Dysk nie odpowiedział na czas (rośnie) | od 1 | od 10 |
| Błędy kabla, CRC (rosną) | od 1 | nigdy |
| Zużycie NVMe | od 85% | od 98% |
| Zużycie innych SSD | od 80% | od 95% |
| Pamięć zapasowa NVMe | blisko progu | na progu lub poniżej |
| Błędy integralności NVMe (rosną) | od 1 | — |
| Wpis w dzienniku błędów dysku | w ostatnich 24 godzinach pracy | — |
| Autotest lub ogólna ocena SMART | — | niezaliczone |

Błędy kabla nigdy nie zmieniają koloru dysku na czerwony: prawie zawsze winny jest kabel lub złącze, a nie sam dysk.

## Jak powstaje prognoza

Prognoza pokazuje ryzyko awarii, oczekiwany czas i pewność oceny. Obliczają ją reguły programu, a nie AI.

- Każdy problem dodaje punkty: wskaźnik poniżej progu producenta — 20, rosnący licznik krytyczny — 15, mniej ważny — 5. Liczą się też temperatura, zużycie i czas pracy.
- Suma punktów daje poziom: **Niskie** — poniżej 15, **Średnie** — od 15, **Wysokie** — od 40, **Krytyczne** — od 70.
- Lista **Czułość** pod przyciskiem **Dla specjalistów…** zmienia surowość: przy wysokiej progi są niższe o 10 punktów, przy niskiej wyższe o 10.
- To prawdopodobieństwo, a nie gwarancja. Dysk może zepsuć się bez ostrzeżenia, dlatego kopia zapasowa jest potrzebna zawsze.

## Co robić, gdy dysk może się zepsuć

1. **Skopiuj ważne pliki** na inny dysk lub do chmury. To najważniejsze.
2. Jeśli dysk się zawiesza, stuka lub znika, otwórz **Odzyskiwanie danych** → **Skopiuj cały dysk**: kopiowanie zacznie się od zdrowych obszarów.
3. **Nie formatuj i nie naprawiaj dysku**, dopóki dane nie są skopiowane: to przyspiesza awarię.
4. Nie uruchamiaj komputera ponownie bez potrzeby: dysk może już nie wystartować.
5. Jeśli nie masz pewności, naciśnij **Zgłoś problem** w tej sekcji i wyślij plik specjaliście.

## Czym różni się HDD od SSD

- **HDD** — dysk twardy z wirującymi talerzami. Wolniejszy, hałasuje, boi się uderzeń, zużywa się mechanicznie. Tańszy przy tej samej pojemności.
- **SSD** — pamięć bez ruchomych części. Szybszy, cichy, nie boi się wstrząsów, ale ma ograniczoną liczbę zapisów.
- **NVMe** — najszybszy rodzaj SSD, podłączany bezpośrednio do płyty głównej.

Program dobiera kontrole do typu dysku: w HDD ważniejszy jest stan powierzchni, w SSD — pozostała żywotność.

## Dlaczego przez USB brakuje części danych

Wiele przejściówek USB **nie przepuszcza** danych autodiagnostyki dysku i program nie może ich uzyskać.

- To nie usterka: dysk może być całkowicie zdrowy.
- Na liście taki dysk jest zwykle szary.
- Spróbuj innej przejściówki lub portu, a do dokładnej kontroli podłącz dysk wewnątrz komputera.
- Kopiowanie plików i kontrola powierzchni przez USB zwykle działają.

## Pendrive’y i karty pamięci

Pendrive’y nie zgłaszają swojego stanu zdrowia. To nie jest usterka.

- Zamiast oceny na karcie widnieje **Brak autodiagnostyki**; są też nazwa, etykieta, system plików i miejsce.
- W **Szczegółach** nie ma temperatury, czasu pracy, prognozy ani wartości SMART: pendrive ich nie ma.
- **Pełne sprawdzenie** otwiera sprawdzanie. **Sprawdzanie pendrive’a** pokazuje, czy rzeczywista pojemność zgadza się z deklarowaną.
- System może ostrzec, że na pendrive’ie kończy się miejsce. To normalne: po sprawdzeniu pliki testowe są usuwane.
- Test prędkości działa dla pendrive’ów.
- W **Pełnym sprawdzeniu** test szybkości pendrive’a lub karty tylko odczytuje nośnik: niczego nie zapisuje i działa, nawet gdy karta nie jest otwarta w menedżerze plików. Prędkość zapisu mierzy sekcja **Test szybkości**.
- Karta **Brak danych** oznacza, że dysk jest podłączony, ale nie udało się go odczytać: widać model i rozmiar.
- **Wymaż dysk…** w sekcji Konserwacja wypełnia pendrive lub kartę zerami. Karta nie ma numeru seryjnego — kreator prosi zamiast tego o wpisanie nazwy dysku (np. sdg) z listy po lewej.
- Jeśli kartę wyjęto lub podmieniono, otwórz kreator ponownie: przed zapisem program sprawdza, czy w gnieździe jest wciąż ten sam nośnik, i odmawia przy podmianie.
- Przycisk **Sprawdź czytnik i kartę** w „Szczegółach” ustala, co jest nie tak: czytnik, styk czy sam nośnik. Sprawdzenie tylko odczytuje dane i prosi o hasło.
- Odpowiedzi sprawdzenia: „czytnik nie odpowiada” — sprawdź czytnik, kabel i port; „brak karty lub styku” — wsuń kartę do końca; „nie inicjalizuje się” — włóż kartę ponownie lub użyj innego czytnika; „nie jest rozpoznawana” — karta nie podaje swojej pojemności; „nośnika nie można odczytać” — nie formatuj go, odzyskaj dane; „sprawdzone obszary dają się odczytać” — szybkie sprawdzenie zaliczone, ale całą kartę bada tylko „Pełne sprawdzenie”. Postęp i wynik każdego kroku widać w szczegółach.
- Jeśli winny jest sam czytnik, sprawdzenie mówi o tym wprost i pokazuje jego odpowiedzi. „Odpowiada z niewłaściwym numerem” to błąd czytnika, a nie karty: przycisk **Obejdź błąd czytnika** włącza odczyt mimo błędu. Czytnik odłączy się na kilka sekund i wróci; do ponownego uruchomienia karty są w nim tylko do odczytu. „Milknie podczas odczytu” — zmień port lub czytnik. „Odczytano inaczej” — kopiuj przez **Ratuj pliki**.
- Program rozpoznaje kartę po znaczniku jej systemu plików. Jeśli wcześniej znaleziono na niej błędy, po podłączeniu pojawią się powiadomienie i wiersz na karcie; nowe czyste sprawdzenie usuwa ostrzeżenie, ale wpis o błędzie zostaje w historii. Formatowanie zmienia znacznik — karta może nie zostać rozpoznana; kopia wykonana obrazem zachowuje ten sam znacznik.
- Karta pokazuje też «Ta karta nie została jeszcze sprawdzona» dla nowej karty i ostrzega «Karta lub czytnik sprawiają problemy» przy błędach odczytu lub częstych resetach portu USB w dzienniku systemu.
- W **Szczegółach** karty blok **Czytnik kart** pokazuje model czytnika i jego gniazda — w którym jest karta, a które jest puste.
- Przycisk **Ratuj pliki** na karcie i w **Szczegółach** kopiuje pliki z chorej karty: jest podłączana tylko do odczytu, każdy plik czytany jest dwa razy i porównywany. Gdy czytnik się zawiesi — pauza, wypnij go i włóż ponownie; kontynuacja na innej karcie zostanie odrzucona. «Uszkodzony» znaczy, że plik się odczytał, ale odczyty się rozeszły; nieczytelne miejsca nie wrócą — robi się dla nich obraz.
- Przycisk **Utwórz obraz** zapisuje całą kartę pamięci do jednego pliku na innym dysku: wybierz dysk z listy, nic nie zostanie z niego usunięte. Inny folder wskażesz przyciskiem **Plik obrazu…**. Jeśli karta jest otwarta w systemie, program zaproponuje jej odmontowanie. Podłączone czytniki, także puste, są wymienione na dole podsumowania.
- Jeśli nie wszystko udało się uratować, kliknij w raporcie **Powtórz w trybie łagodnym**. Ma trzy opcje: małe porcje (czytnik się zawiesza), więcej powtórzeń (odczyty rozbieżne) i zachowanie czytelnej części (pliku nie da się odczytać). Powtarzane są tylko pliki uszkodzone i nieuratowane.
- Przycisk **Wydobądź pliki z obrazu** w raporcie ratowania wydobywa pliki z już utworzonego obrazu: najpierw według zapisów systemu plików — tak wracają nazwy i foldery, ptaszek dodaje też usunięte — a to, co system plików zapomniał, znajduje PhotoRec wg zawartości. Metoda „wg zawartości” nie zna ani nazw, ani folderów: takie pliki przychodzą jako f0001.jpg. Zanim dane zostaną uratowane, nie używaj karty i nie formatuj jej — nowe zdjęcia nadpisują usunięte. „Uszkodzony” — plik nie doczytał się do końca albo dekoder wykrył uszkodzenie; takich plików nie usuwamy.


## Kopie zapasowe według harmonogramu

DiskManager **nie robi** kopii zapasowych według harmonogramu. Służą do tego sprawdzone programy:

- **[Déjà Dup](https://wiki.gnome.org/Apps/DejaDup)** — proste automatyczne kopiowanie plików.
- **[Timeshift](https://github.com/teejee2008/timeshift)** — migawki systemu, aby cofnąć go po nieudanej aktualizacji.

Sekcja **Odzyskiwanie danych** służy do czego innego: ratuje dane z dysku, który już się psuje. Uważnie sprawdź, który dysk wybrano jako cel: wszystko na nim zostanie skasowane.

## Zgłaszanie problemu

1. Naciśnij **Zgłoś problem** w tej sekcji i wybierz, gdzie zapisać archiwum ZIP.
2. Dołącz archiwum do zgłoszenia problemu na [GitHubie](https://github.com/solvikit/diskmanager/issues).
3. Zawiera tylko informacje techniczne: stan dysku, historię kontroli, prognozę i dane systemu. **Nie ma tam plików osobistych**, a numer seryjny jest ukryty, ale jest model dysku.

Jeśli dysków jest kilka, archiwum dotyczy wybranego, a gdy żaden nie jest wybrany — pierwszego z listy.

## Tryb prosty i ekspercki

- **Prosty** — zalecany wszystkim: zrozumiałe teksty i tylko bezpieczne działania.
- **Ekspercki** — szczegóły techniczne i niebezpieczne operacje.

**Jak włączyć:** **Ustawienia** → **Dla specjalistów…** → **Zaawansowane** → **Tryb eksperta** → **Włącz**. Trzeba wpisać zdanie `I KNOW WHAT I AM DOING`. Wyłącza go ten sam przycisk, bez potwierdzenia.

**Co się pojawia:** karty **Zależności i baza wiedzy** i **Serwer MCP**, naprawa systemu plików, sprzętowy reset dysku i techniczne opisy kontroli.

Osobno działa przełącznik trybu operacji w menu ikony: w trybie **Auto** program tylko obserwuje, a niebezpieczne działania są dostępne wyłącznie w trybie **Ręczny**.

## Ustawienia i składniki

- **Język i rozmiar czcionki.** Nowy język działa po ponownym uruchomieniu programu.
- **Częstotliwość kontroli.** Od jednej kontroli na minutę do jednej na godzinę; zwykle wystarcza 5 minut.
- **Powiadomienia e-mail…** Program wyśle e-mail, gdy dysk zacznie zawodzić. E-maile są wysyłane tylko wtedy, gdy program działa.
- **Składniki.** Na dole sekcji widać, których programów brakuje i do czego służą. Zainstalujesz je przyciskiem **Zainstaluj**.
- Ustawienia są w `~/.config/diskmanager/config.ini`, historia w `~/.local/share/diskmanager/`.

## Asystenci AI: połączenie przez MCP

Program można połączyć z asystentem AI, który obsługuje protokół MCP (na przykład Claude, Cursor lub Windsurf). Będzie mógł czytać dane o dyskach, wyjaśniać je prostymi słowami, a za Twoją zgodą uruchamiać kontrole. Domyślnie dostęp jest wyłączony.

**Jak połączyć:**

1. W programie otwórz **Ustawienia** → **Dostęp AI** i włącz **Zezwól asystentom AI korzystać z programu**.
2. Dodaj serwer do ustawień MCP swojego asystenta AI:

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

3. W Claude Code wystarczy jedno polecenie: `claude mcp add diskmanager -- /opt/diskmanager/bin/diskmanager-mcp`
4. Uruchom ponownie asystenta AI i zapytaj: „Jakie dyski są podłączone?”

**Co AI może odczytać:** listę dysków, wskaźniki SMART, prognozę, historię kontroli, dziennik błędów dysku i zmianę dowolnego wskaźnika w czasie.

**Ważne o prywatności.** Sam program nie wysyła danych o dyskach do internetu. Asystent AI otrzymuje jednak modele, numery seryjne i wskaźniki dysków, a jeśli działa w chmurze, te dane trafią do jego właściciela. Jeśli Ci to nie odpowiada, użyj lokalnej AI (sekcja o Ollama).

## Analiza i prognoza z pomocą AI

Gdy asystent jest połączony, pytaj zwykłymi słowami. Przykłady:

- „Sprawdź stan wszystkich dysków i powiedz, który wymienić najpierw”.
- „Pokaż, jak zmieniały się zastąpione sektory na /dev/sda, i wyjaśnij, czy wzrost przyspiesza”.
- „Porównaj ostatnią kontrolę powierzchni z poprzednią”.
- „Przeczytaj dziennik błędów dysku: problem jest w dysku czy w kablu?”
- „Zrób prognozę na pół roku na podstawie zużycia SSD i temperatury”.
- „Ułóż plan: co sprawdzić dziś, a co za miesiąc”.

**Jak uzyskać przydatną odpowiedź:**

- Pozwól programowi popracować przynajmniej kilka dni: trendy powstają z zebranej historii.
- Proś AI o podanie wskaźników i dat, na których opiera wniosek, i porównaj je z programem.
- Prognoza AI to opinia. Nie zmienia oceny programu, a decyzja o wymianie dysku należy do Ciebie.

**Testy i naprawa na prośbę AI.** Trzy pozycje w bloku **Dostęp AI** pozwalają AI prosić o działania. Wszystkie są domyślnie wyłączone:

- **Testy bez zapisu: autotest, sprawdzanie powierzchni** — dane się nie zmieniają.
- **Naprawa systemu plików i test badblocks** — zapisuje na dysku, więc najpierw zrób kopię.
- **Niebezpieczne działania: ponowny zapis sektorów i reset dysku** — część danych może zostać utracona.

**Jak to przebiega:**

1. AI prosi i pojawia się okno: który dysk, co chce zrobić, na jak długo i po co.
2. **Zezwól…** zapyta o hasło, **Zmień zakres** pozwoli usunąć to, co zbędne. Zamknięcie okna oznacza odmowę.
3. Niebezpieczne działania wymagają osobnego zaznaczenia i odpowiedzi, czy istnieje kopia danych.
4. Po upływie czasu AI nie zacznie niczego nowego, ale rozpoczęte zadanie dokończy. **Cofnij wszystkie zezwolenia AI** zatrzymuje także to.

Na dysku systemowym AI może uruchomić tylko autotest. Formatowanie, kasowanie i kopiowanie dysków nigdy nie jest dostępne dla AI.

## Lokalna AI (Ollama)

Funkcja eksperymentalna: model na Twoim komputerze wyjaśnia prognozę prostymi słowami. Dane nie trafiają do sieci. **Ryzyko zawsze oceniają reguły programu**, a tekst AI na nie nie wpływa.

1. Zainstaluj Ollama: `curl -fsSL https://ollama.com/install.sh | sh`
2. Pobierz model, na przykład: `ollama pull qwen2.5:3b`
3. Otwórz **Ustawienia** → **Dla specjalistów…** i włącz **Włącz warstwę LLM (wyjaśnienia i zalecenia)**.
4. Naciśnij **Sprawdź połączenie** i w razie potrzeby wybierz model.

- **Tryby:** **Tylko wyjaśnienia** lub **Wyjaśnienia + zalecenia** (porady są oznaczone osobno).
- **Gdzie to widać:** w bloku **Wyjaśnienie AI (eksperymentalne)** w prognozie i w wierszu raportu pełnego sprawdzenia.
- Model otrzymuje tylko fakty techniczne: typ dysku, temperaturę, znalezione problemy. Numer seryjny i ścieżki plików nie są przekazywane.
- Jeśli Ollama jest wyłączona lub długo odpowiada, blok po prostu się nie pojawia.
- Małe modele mogą się mylić i gorzej znać niektóre języki.

## Skróty klawiszowe

- **F5** — odśwież stan dysków.
- **F1** — otwórz pomoc.
- **Ctrl + ,** — otwórz ustawienia.

## Częste pytania

**Program nie widzi dysku.** Podłącz go ponownie. Jeśli nie ma go też w innych programach, problem jest w kablu, porcie lub samym dysku.

**Pojawia się prośba o hasło administratora.** Niektóre kontrole wymagają uprawnień systemowych. Jeśli anulujesz, kontrola po prostu się nie uruchomi.

**Błędów jest dużo, a dysk jest zielony.** Tak ma być, jeśli błędy są stare i już nie rosną. Więcej w sekcji o licznikach.

**Jak całkowicie zamknąć program.** Prawy przycisk na ikonie w zasobniku → **Zakończ**. Jeśli tylko zamkniesz okno, monitorowanie będzie działać dalej.

**Czy można pracować z terminala?** Tak, do odczytu danych: `/opt/diskmanager/bin/diskmanager-cli status`. Wszystkie polecenia pokaże `--help`.

## Dla doświadczonych: techniki na poziomie Victorii

- **Sprawdzanie powierzchni** — odczyt całego dysku z mapą opóźnień. Obszary wolniejsze niż 150 ms dają się jeszcze odczytać, ale z trudem. Dane się nie zmieniają. Program zapamiętuje wolne i nieczytelne miejsca, a raport z następnej kontroli pokazuje, które pozostały, zniknęły lub się pojawiły.
- **Odświeżanie wolnych bloków** — wolny blok jest odczytywany i zapisywany z powrotem tymi samymi danymi, a dysk sam decyduje, czy zastąpić sektor. Tylko dla HDD bez przejściówki USB. Program sam odmontuje partycje, a potem zamontuje je z powrotem. Po zapisie ponownie odczyta bloki, a mapa pokaże nowy czas odpowiedzi. Najpierw zrób kopię: zanik zasilania podczas zapisu zniszczy blok.
- **Test pozycjonowania** — odczyty ze skokami głowic. Równe 5–15 ms to norma dla HDD, duży rozrzut oznacza zużytą mechanikę. Dane się nie zmieniają.
- **AAM** — stare ustawienie „ciszej lub szybciej”. Dyski nowsze niż z 2010 roku zwykle je ignorują.
- **HPA i DCO** — ukryty obszar i fabryczne ustawienie pojemności. Tylko podgląd: usunięcie może uszkodzić partycje.
- **Hasło dysku (ATA Security)** — widać tylko stan: zapomniane hasło blokuje dysk na zawsze.

**Czego program celowo nie robi:** nie pracuje bezpośrednio z portami kontrolera, nie zmienia tabel serwisowych oprogramowania układowego i nie wyłącza głowic. Do tego potrzebny jest sprzęt laboratoryjny, taki jak PC-3000.
