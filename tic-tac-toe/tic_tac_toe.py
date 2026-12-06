import pygame
import sys
from pygame.colordict import THECOLORS

pygame.init()
clock = pygame.time.Clock()
WIDTH, HEIGHT = 600, 600
screen = pygame.display.set_mode((WIDTH, HEIGHT))
pygame.display.set_caption("Tic Tac Toe")

CELL_SIZE = 200
PLAYER_RADIUS = 15
PLAYER_SPEED = 5

player_x = WIDTH // 2
player_y = HEIGHT // 2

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


def check_winner(board: list) -> str:
    """Visszaadja a nyertest ("X" vagy "O"), ha nincs nyertes, üres stringet"""
    for line in WIN_LINES:
        a = board[line[0]]
        b = board[line[1]]
        c = board[line[2]]
        if a == b and b == c:
            if a == "X" or a == "O":
                return a
    return ""


running = True

while running:
    for event in pygame.event.get():
        if event.type == pygame.QUIT:
            running = False

    keys = pygame.key.get_pressed()
    if keys[pygame.K_LEFT]:
        player_x -= PLAYER_SPEED
    if keys[pygame.K_RIGHT]:
        player_x += PLAYER_SPEED
    if keys[pygame.K_DOWN]:
        player_y += PLAYER_SPEED
    if keys[pygame.K_UP]:
        player_y -= PLAYER_SPEED

    if player_x < PLAYER_RADIUS:
        player_x = PLAYER_RADIUS
    if player_x > WIDTH - PLAYER_RADIUS:
        player_x = WIDTH - PLAYER_RADIUS
    if player_y < PLAYER_RADIUS:
        player_y = PLAYER_RADIUS
    if player_y > HEIGHT - PLAYER_RADIUS:
        player_y = HEIGHT - PLAYER_RADIUS

    # SPACE: jel lerakása arra a mezőre, ahol a játékos áll
    if keys[pygame.K_SPACE] and vege == False:
        oszlop = player_x // CELL_SIZE
        sor = player_y // CELL_SIZE
        index = sor * 3 + oszlop

        if board[index] == "":
            board[index] = current_player
            lepesek += 1

            winner = check_winner(board)
            if winner == "X" or winner == "O":
                print(f"{winner} nyert!")
                pygame.display.set_caption(f"{winner} nyert! - R = új játék")
                vege = True
            elif lepesek == 9:
                print("Döntetlen!")
                pygame.display.set_caption("Döntetlen! - R = új játék")
                vege = True
            else:
                if current_player == "X":
                    current_player = "O"
                else:
                    current_player = "X"
                pygame.display.set_caption(f"Tic Tac Toe - {current_player} jön")

    # R: új játék
    if keys[pygame.K_r]:
        board = ["", "", "", "", "", "", "", "", ""]
        current_player = "X"
        lepesek = 0
        vege = False
        pygame.display.set_caption("Tic Tac Toe - X jön")

    screen.fill(THECOLORS['darkgreen'])

    # mezők kirajzolása
    for i, mezo in enumerate(board):
        sor = i // 3
        oszlop = i - sor * 3
        x = oszlop * CELL_SIZE + CELL_SIZE // 2
        y = sor * CELL_SIZE + CELL_SIZE // 2

        if mezo == "X":
            pygame.draw.circle(screen, THECOLORS['red'], (x, y), 70)
        elif mezo == "O":
            pygame.draw.circle(screen, THECOLORS['blue'], (x, y), 70)
        else:
            pygame.draw.circle(screen, THECOLORS['white'], (x, y), 10)

    # a játékos (ezzel választunk mezőt)
    pygame.draw.circle(screen, THECOLORS['yellow'], (player_x, player_y), PLAYER_RADIUS)

    pygame.display.flip()
    clock.tick(60)

pygame.quit()
sys.exit()
