"""Run the typed voice workflow from the lab directory with python -B -m voice."""

from dataclasses import asdict
import json

from . import Draft
from .fixtures import ALIASES, targets


def main():
    print("Wpisz np. Uruchom testy projektu Łącznik API na ubuntu-lab.")
    draft = Draft(input("Transkrypcja: "))
    while True:
        try:
            preview = draft.preview(ALIASES, targets())
            print(json.dumps(asdict(preview), ensure_ascii=False))
        except ValueError as error:
            print(error)
        choice = input("Wybierz Potwierdź, Edytuj lub Anuluj: ").strip().casefold()
        if choice == "anuluj":
            draft.cancel()
            print("Anulowano szkic.")
            return
        if choice == "edytuj":
            draft.edit(input("Nowa transkrypcja: "))
        if choice == "potwierdź":
            try:
                draft.confirm(targets(), lambda action: print(
                    json.dumps({"labDispatch": asdict(action)}, ensure_ascii=False)))
            except ValueError as error:
                print(error)
            else:
                return


if __name__ == "__main__":
    try:
        main()
    except EOFError:
        print("Anulowano szkic.")
