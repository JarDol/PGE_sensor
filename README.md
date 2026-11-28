# PGE Sensor

Integracja Home Assistant oraz skrypt CLI do pobierania informacji o rozliczeniach i rachunkach z portalu PGE (eBOK).

## Funkcje

- **Integracja Home Assistant** - automatyczne tworzenie sensorów dla stanu konta, terminów płatności oraz parametrów zużycia energii.
- **Wiele kont rozliczeniowych** - wybór jednego lub wszystkich dostępnych kont; każde tworzy osobne urządzenie w HA.
- **Szczegółowe dane** - m.in. energia pobrana, wprowadzona, wartość rozliczenia, magazyn energii i okres rozliczeniowy.
- **Skrypt CLI** - opcjonalny skrypt `pge_scraper.py` dla szybkiej kontroli salda z poziomu konsoli.

## Wymagania

- Aktywne konto w serwisie https://ebok.gkpge.pl.
- Instancja Home Assistant (dla integracji) lub Python 3.10+ (dla skryptu CLI).

## Sensory

Integracja tworzy następujące sensory dla każdego skonfigurowanego konta rozliczeniowego.
Domyślne identyfikatory mają postać `sensor.pge_<PPE>_<sufiks>`, jeśli PPE jest znany; inne przypadki opisano w sekcji [Identyfikatory encji](#identyfikatory-encji).

| Sufiks ID | Nazwa | Opis | Wartość |
|-----------|-------|------|---------|
| `saldo` | PGE Saldo | Kwota pozostała do zapłaty. W atrybutach m.in. data i status płatności, numer faktury. | PLN |
| `termin_platnosci` | PGE Termin płatności | Data, do której należy opłacić rachunek. | data |
| `kwota_faktury` | PGE Kwota ostatniego dokumentu płatności | Kwota najnowszego dokumentu płatności (faktury lub prognozy). | PLN |
| `biezaca_platnosc` | PGE Bieżąca płatność | Kwota do zapłaty wyłącznie za najnowszy dokument. | PLN |
| `actual_invoice_amount` | PGE Kwota rzeczywistej faktury rozliczeniowej | Kwota najnowszej faktury rzeczywistej (nie prognozy). | PLN |
| `energia_pobrana` | PGE Pobór w ostatnim rzeczywistym rozliczeniu | Energia pobrana z sieci w okresie ostatniej faktury rzeczywistej. | kWh |
| `energia_wprowadzona` | PGE Oddanie w ostatnim rzeczywistym rozliczeniu | Energia wprowadzona do sieci (prosumenci). | kWh |
| `forecast_energy` | PGE Prognozowany pobór — dokument płatności | Pobór przyjęty w fakturze prognozowanej. | kWh |
| `settlement_value_pln` | PGE Wartość rozliczenia energii (PLN) | Wartość energii z rzeczywistego rozliczenia (nie końcowa kwota faktury). | PLN |
| `magazyn_energii` | PGE Bank po opuście — ostatnie rozliczenie | Energia do odebrania z banku (suma S1/S2 po opuście), historia w atrybutach. | kWh |
| `energy_storage_1` / `energy_storage_2` | PGE Bank S1 / S2 po opuście | Saldo banku w strefie S1 / S2 po zastosowaniu współczynnika PGE. | kWh |
| `bank_date` | PGE Data potwierdzonego salda banku | Data, na którą obowiązuje saldo banku (koniec okresu faktury). | data |
| `okres_rozliczeniowy` | PGE Okres rozliczeniowy | Przedział dat ostatniej faktury rzeczywistej. | tekst |
| `magazyn_biezacy` | PGE Magazyn energii — bieżący z licznika | Bank wyliczony na podstawie lokalnych liczników. | kWh |
| `zuzycie_do_zaplaty_biezace` | PGE Zużycie do zapłaty — bieżący okres | Pobór niepokryty bankiem w bieżącym okresie, wyliczony z liczników. | kWh |
| `zuzycie_do_zaplaty_poprzedni_okres` | PGE Zużycie do zapłaty — poprzedni okres | Pobór niepokryty bankiem w poprzednim okresie, wyliczony z liczników. | kWh |

Sensory energii i banku z faktur opisują ostatni rozliczony okres, a nie bieżący stan licznika. Nie należy ich używać jako źródła w panelu Energia. Trzy sensory z liczników wymagają wskazania obu lokalnych liczników (patrz niżej).
Szczegóły: [docs/settlement-sensors.md](docs/settlement-sensors.md).

Sensor „Zużycie po rozliczeniu” został wycofany w wersji 1.6.0 (pokazywał wartość w PLN jako kWh) i jest automatycznie wyłączany. Jego historia jest zachowana.
Koordynator aktualizuje dane co 8 godzin, a w przypadku błędu (np. przerwa techniczna eBOK) ponawia próby co 30 minut.

## Instalacja

### Opcja 1: HACS (Zalecana)

Kliknij poniższy przycisk, aby automatycznie dodać repozytorium do HACS:

[![Otwórz w HACS](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=procaktomasz&repository=PGE_sensor&category=integration)

Lub ręcznie:

1. Otwórz HACS w Home Assistant.
2. Kliknij trzy kropki w prawym górnym rogu.
3. Wybierz **Custom repositories**.
4. W polu URL wpisz: `https://github.com/procaktomasz/PGE_sensor`
5. W polu Category wybierz: **Integration**.
6. Kliknij Add, a następnie wyszukaj "PGE Sensor" i zainstaluj komponent.
7. Zrestartuj Home Assistant.

### Opcja 2: Instalacja manualna

1. Skopiuj folder `custom_components/pge_sensor` do folderu `config/custom_components/` w konfiguracji HA.
2. Zrestartuj Home Assistant.

## Konfiguracja

1. Przejdź do: **Konfiguracja** > **Urządzenia i Usługi** > **Dodaj integrację**.
2. Wyszukaj **PGE Sensor**.
3. Podaj swoje dane logowania do serwisu eBOK.
4. Jeśli dostępnych jest wiele kont rozliczeniowych, instalator wyświetli je z dostępnymi adresami punktów poboru, numerami PPE i kont oraz oznaczeniami (domyślne, prosument, ARCHIWALNE). Można dodać wszystkie naraz lub wybrane konto. Aby dodać kolejne, uruchom konfigurację ponownie z tymi samymi danymi.
5. Opcjonalnie wskaż liczniki energii pobranej i oddanej (patrz niżej). Można je dodać lub zmienić później przyciskiem **Konfiguruj** przy integracji.

### Bieżący magazyn energii z licznika

PGE pokazuje bank energii tylko na dzień ostatniego rzeczywistego rozliczenia. Jeśli wskażesz liczniki energii pobranej i oddanej (np. z licznika dwukierunkowego, falownika lub Shelly), integracja doliczy do tego banku Twoje odczyty od dnia po zakończeniu rozliczonego okresu:

- energia oddana w danym miesiącu trafia do banku po przemnożeniu przez współczynnik opustu PGE (np. 0,8),
- pobór zużywa najpierw najstarsze partie energii,
- partie wygasają po 12 miesiącach,
- magazyn nie schodzi poniżej zera — gdy zabraknie w nim energii, dalszy pobór trafia do sensora **Zużycie do zapłaty — bieżący okres** i jest spłacany z kolejnych oddań.

Magazyn i oba liczniki zużycia do zapłaty pochodzą z tego samego wyliczenia: dopóki magazyn ma kWh, zużycie do zapłaty wynosi 0. Okres to `sensor.pge_<PPE>_okres_rozliczeniowy` z ostatniej faktury rzeczywistej — liczenie bieżące startuje dzień po jego końcu i zeruje się dopiero, gdy w eBOK pojawi się kolejna faktura z nowym okresem (nie w dniu końca okresu).

**Zużycie do zapłaty — poprzedni okres** liczy ten sam algorytm dla okresu z ostatniej faktury: startuje z magazynu z faktury wcześniejszej i używa Twoich liczników z tego okresu. Atrybuty pozwalają porównać wynik z fakturą: `pobrana_od_startu` / `pobrana_faktura`, `oddana_od_startu` / `oddana_faktura` oraz `magazyn_wyliczony_na_koniec` / `magazyn_z_faktury`. Wymaga statystyk liczników za cały ten okres i faktury z poprzedniego okresu w eBOK.

Wymagania:

- oba liczniki muszą być narastającymi sensorami energii (`device_class: energy`, `state_class: total_increasing` lub `total`) z historią w statystykach długoterminowych — takie, jakie można wybrać w panelu Energia,
- statystyki muszą sięgać początku bieżącego okresu (dnia po końcu ostatniego rozliczenia); bez tego sensor jest niedostępny, a w logu pojawia się ostrzeżenie,
- obsługiwane są taryfy jednostrefowe (np. G11); przy koncie z bankiem w dwóch strefach sensor pozostaje niedostępny.

W ustawieniach (kreator lub **Konfiguruj**) można też ustawić:

- **Dokładność** (0,01 / 0,1 / 0,5 / 1 kWh, domyślnie 0,1) — krok zaokrąglenia stanu i atrybutów energii. Sensor zmienia wartość dopiero o pełny krok, więc większy krok oznacza rzadsze aktualizacje i mniej wpisów w bazie.
- **Współczynnik opustu** — domyślnie puste: używany jest współczynnik podany przez PGE w ostatnim rozliczeniu, a gdy PGE go nie podało — 0,8. Wpisana wartość (np. 0,7 dla instalacji 10–50 kW) zastępuje oba. Atrybut `factor_zrodlo` pokazuje, skąd pochodzi użyty współczynnik (`PGE`, `ręczny`, `domyślny`), a `factor_pge` — wartość od PGE.

Odczyty z początku każdego miesiąca pobierane są ze statystyk co godzinę, a wartość przeliczana jest przy każdej zmianie stanu licznika. W atrybutach sensora znajdziesz m.in. pobór i oddanie od początku okresu, deficyt, energię, która wygasła, oraz listę partii z datą wygaśnięcia (`partie`, `najblizsze_wygasniecie`).

### Identyfikatory encji

Domyślny identyfikator encji zawiera numer punktu poboru (PPE), np. `sensor.pge_<PPE>_saldo` lub `sensor.pge_<PPE>_magazyn_energii`. Numer PPE oznacza fizyczny punkt i nie zmienia się, gdy PGE zmienia numer konta rozliczeniowego. Jeśli nie można ustalić jednego PPE, używany jest numer konta; jeśli również on jest niedostępny, identyfikator nie zawiera numeru.

Przy pierwszym uruchomieniu wersji z tą zmianą integracja próbuje jednorazowo przemianować istniejące encje na nowy wzorzec, gdy PPE jest znany. Jeśli docelowy identyfikator jest już zajęty, dana encja nie jest przemianowana. Home Assistant przenosi historię i statystyki przemianowanych encji, ale karty i automatyzacje używające starych nazw trzeba poprawić. Późniejsze ręczne zmiany nazw nie są nadpisywane.

### Zmiana konta rozliczeniowego przez PGE

Gdy PGE zarchiwizuje skonfigurowane konto, a ten sam punkt poboru pojawi się na nowym, aktywnym koncie, w **Ustawienia → Naprawy** pojawi się zgłoszenie „PGE zastąpiło konto rozliczeniowe”. Po jego zatwierdzeniu integracja zaczyna pobierać dane z nowego konta, a encje, ich nazwy i cała historia pozostają bez zmian.

- Zanim zatwierdzisz, opłać fakturę końcową starego konta — po przeniesieniu jego saldo nie jest już śledzone.
- Nowe konto może jeszcze nie mieć faktury rozliczeniowej; do tego czasu sensory rozliczenia i banku mogą być niedostępne.
- Jeśli nowe konto zostało już dodane jako osobna integracja, usuń ją przed zatwierdzeniem naprawy.
- Zgłoszenie nie pojawi się, jeśli ten sam punkt jest na kilku aktywnych kontach (nie da się wtedy jednoznacznie wskazać następcy).
## Rozwiązywanie problemów

- Jeśli logowanie kończy się błędem, sprawdź czy portal eBOK nie wymaga autoryzacji SMS/e-mail (zaloguj się ręcznie w przeglądarce i zaakceptuj żądanie).
- Zmiany na stronie eBOK mogą powodować tymczasowy brak danych w sensorach. 
- Aby włączyć logowanie dla integracji, dodaj w `configuration.yaml`:

```yaml
logger:
  logs:
    custom_components.pge_sensor: debug
```

## Nota prawna

Projekt licencjonowany na zasadach MIT. Jest to projekt prywatny, niepowiązany, niesponsorowany ani niewspierany przez PGE Polska Grupa Energetyczna S.A. Nazwy i znaki towarowe należą do ich właścicieli i służą wyłącznie do celów identyfikacyjnych.
Źródłem danych dla integracji jest https://ebok.gkpge.pl/.
