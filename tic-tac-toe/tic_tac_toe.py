# Tic Tac Toe
# Nyilak: mező kiválasztása, SPACE: jel lerakása, R: új játék

import pygame
import sys
from pygame.colordict import THECOLORS

pygame.init()

WIDTH, HEIGHT = 600, 720
screen = pygame.display.set_mode((WIDTH, HEIGHT))
pygame.display.set_caption("Tic Tac Toe")
clock = pygame.time.Clock()

CELL_SIZE = 200
RADIUS = 70

# betűtípusok a kiíráshoz
font_nagy = pygame.font.SysFont("arial", 36, bold=True)
font_kicsi = pygame.font.SysFont("arial", 22)

# a tábla 9 mezője, "" = üres
board = ["", "", "", "", "", "", "", "", ""]
current_player = "X"
lepesek = 0
vege = False
nyero_sor = []
uzenet = "X jön"

# a kijelölt mező
sel_sor = 1
sel_oszlop = 1

# a nyerő sorok
WIN_LINES = [
    [0, 1, 2], [3, 4, 5], [6, 7, 8],
    [0, 3, 6], [1, 4, 7], [2, 5, 8],
    [0, 4, 8], [2, 4, 6],
]


def check_winner(board: list) -> list:
    """Visszaadja a nyerő sort, ha nincs nyertes, üres listát"""
    for line in WIN_LINES:
        a = board[line[0]]
        b = board[line[1]]
        c = board[line[2]]
        if a == b and b == c:
            if a == "X" or a == "O":
                return line
    return []


# vezérlés kiírása a terminálba is
print("VEZÉRLÉS:")
print("  Nyilak - mező kiválasztása (zöld)")
print("  SPACE  - jel lerakása (X = piros, O = kék)")
print("  R      - új játék")

running = True
while running:
    for event in pygame.event.get():
        if event.type == pygame.QUIT:
            running = False

        if event.type == pygame.KEYDOWN:
            # mozgás a mezők között
            if event.key == pygame.K_LEFT and sel_oszlop > 0:
                sel_oszlop -= 1
            if event.key == pygame.K_RIGHT and sel_oszlop < 2:
                sel_oszlop += 1
            if event.key == pygame.K_UP and sel_sor > 0:
                sel_sor -= 1
            if event.key == pygame.K_DOWN and sel_sor < 2:
                sel_sor += 1

            # jel lerakása
            if event.key == pygame.K_SPACE and vege == False:
                index = sel_sor * 3 + sel_oszlop
                if board[index] == "":
                    board[index] = current_player
                    lepesek += 1

                    nyero_sor = check_winner(board)
                    if len(nyero_sor) > 0:
                        print(f"{current_player} nyert!")
                        uzenet = f"{current_player} nyert!"
                        vege = True
                    elif lepesek == 9:
                        print("Döntetlen!")
                        uzenet = "Döntetlen!"
                        vege = True
                    else:
                        if current_player == "X":
                            current_player = "O"
                        else:
                            current_player = "X"
                        uzenet = f"{current_player} jön"

            # új játék
            if event.key == pygame.K_r:
                board = ["", "", "", "", "", "", "", "", ""]
                current_player = "X"
                lepesek = 0
                vege = False
                nyero_sor = []
                uzenet = "X jön"

    screen.fill(THECOLORS["black"])

    # mezők
    for i, mezo in enumerate(board):
        sor = i // 3
        oszlop = i - sor * 3
        x = oszlop * CELL_SIZE
        y = sor * CELL_SIZE

        color = THECOLORS["white"]
        if sor == sel_sor and oszlop == sel_oszlop:
            color = THECOLORS["lightgreen"]
        for n in nyero_sor:
            if n == i:
                color = THECOLORS["yellow"]

        pygame.draw.rect(screen, color, (x + 5, y + 5, CELL_SIZE - 10, CELL_SIZE - 10))

        center = (x + CELL_SIZE // 2, y + CELL_SIZE // 2)
        if mezo == "X":
            pygame.draw.circle(screen, THECOLORS["red"], center, RADIUS)
        elif mezo == "O":
            pygame.draw.circle(screen, THECOLORS["blue"], center, RADIUS)

    # alul: ki jön / ki nyert, és a vezérlés
    felirat = font_nagy.render(uzenet, True, THECOLORS["white"])
    screen.blit(felirat, (20, 610))

    vezerles = font_kicsi.render("Nyilak: mező választás   SPACE: lerakás   R: új játék", True, THECOLORS["lightgray"])
    screen.blit(vezerles, (20, 670))

    pygame.display.flip()
    clock.tick(60)

pygame.quit()
sys.exit()
