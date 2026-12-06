import tkinter as tk

# Tic Tac Toe - semmit nem kell hozzá telepíteni, a tkinter benne van a Pythonban

ablak = tk.Tk()
ablak.title("Tic Tac Toe")
ablak.resizable(False, False)

# a tábla 9 mezője, "" = üres
board = ["", "", "", "", "", "", "", "", ""]
current_player = "X"
lepesek = 0
vege = False

# a nyerő sorok
WIN_LINES = [
    [0, 1, 2], [3, 4, 5], [6, 7, 8],
    [0, 3, 6], [1, 4, 7], [2, 5, 8],
    [0, 4, 8], [2, 4, 6],
]


def check_winner(board: list) -> list:
    """Visszaadja a nyerő sort (3 index), ha nincs nyertes, üres listát"""
    for line in WIN_LINES:
        a = board[line[0]]
        b = board[line[1]]
        c = board[line[2]]
        if a == b and b == c:
            if a == "X" or a == "O":
                return line
    return []


def kattintas(index: int):
    """Ez fut le, ha rákattintunk egy mezőre"""
    global current_player, lepesek, vege

    if vege == True:
        return
    if board[index] == "X" or board[index] == "O":
        return  # foglalt mező

    board[index] = current_player
    lepesek += 1

    if current_player == "X":
        gombok[index].config(text="X", fg="red")
    else:
        gombok[index].config(text="O", fg="blue")

    nyero_sor = check_winner(board)
    if len(nyero_sor) == 3:
        for i in nyero_sor:
            gombok[i].config(bg="yellow")
        felirat.config(text=f"{current_player} nyert!")
        vege = True
    elif lepesek == 9:
        felirat.config(text="Döntetlen!")
        vege = True
    else:
        if current_player == "X":
            current_player = "O"
        else:
            current_player = "X"
        felirat.config(text=f"{current_player} jön")


def uj_jatek():
    """Mindent visszaállít az elejére"""
    global current_player, lepesek, vege

    for i in range(9):
        board[i] = ""
        gombok[i].config(text="", bg="white")
    current_player = "X"
    lepesek = 0
    vege = False
    felirat.config(text="X jön")


# felül a felirat: ki jön / ki nyert
felirat = tk.Label(ablak, text="X jön", font=("Arial", 24, "bold"))
felirat.grid(row=0, column=0, columnspan=3, pady=10)

# a 9 mező (gombok)
gombok = []
for i in range(9):
    sor = i // 3
    oszlop = i - sor * 3
    gomb = tk.Button(ablak, text="", font=("Arial", 48, "bold"), width=3, height=1,
                     bg="white", command=lambda i=i: kattintas(i))
    gomb.grid(row=sor + 1, column=oszlop, padx=3, pady=3)
    gombok.append(gomb)

# alul az új játék gomb
uj_gomb = tk.Button(ablak, text="Új játék", font=("Arial", 18), command=uj_jatek)
uj_gomb.grid(row=4, column=0, columnspan=3, pady=10)

ablak.mainloop()
