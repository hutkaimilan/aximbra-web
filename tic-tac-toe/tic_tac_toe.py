import pygame
import sys
from pygame.colordict import THECOLORS

pygame.init()

WIDTH, HEIGHT = 450, 450
CELL_SIZE = WIDTH // 3
screen = pygame.display.set_mode((WIDTH, HEIGHT))
pygame.display.set_caption("Tic Tac Toe")
clock = pygame.time.Clock()
font = pygame.font.SysFont("consolas", 40)

# a 8 nyerő sor (indexek a board listában)
WIN_LINES = [
    (0, 1, 2), (3, 4, 5), (6, 7, 8),  # sorok
    (0, 3, 6), (1, 4, 7), (2, 5, 8),  # oszlopok
    (0, 4, 8), (2, 4, 6),             # átlók
]


def new_game():
    """ új játék: üres tábla, X kezd """
    return ["", "", "", "", "", "", "", "", ""], "X"


def check_winner(board: list):
    """ visszaadja: (eredmény, nyerő sor) - eredmény: "X", "O", "draw" vagy None """
    for line in WIN_LINES:
        a, b, c = line
        if board[a] != "" and board[a] == board[b] == board[c]:
            return board[a], line
    if "" not in board:
        return "draw", None
    return None, None


def cell_center(index: int):
    """ a mező közepének koordinátái """
    col = index % 3
    row = index // 3
    return col * CELL_SIZE + CELL_SIZE // 2, row * CELL_SIZE + CELL_SIZE // 2


def draw_board(board, winner, win_line, current_player):
    screen.fill(THECOLORS['darkgreen'])

    # rács
    for i in range(1, 3):
        pygame.draw.line(screen, THECOLORS['white'], (i * CELL_SIZE, 0), (i * CELL_SIZE, HEIGHT), 4)
        pygame.draw.line(screen, THECOLORS['white'], (0, i * CELL_SIZE), (WIDTH, i * CELL_SIZE), 4)

    # jelek
    for i in range(9):
        x, y = cell_center(i)
        size = int(CELL_SIZE * 0.3)
        highlighted = win_line is not None and i in win_line
        if board[i] == "X":
            color = THECOLORS['yellow'] if highlighted else THECOLORS['orange']
            pygame.draw.line(screen, color, (x - size, y - size), (x + size, y + size), 10)
            pygame.draw.line(screen, color, (x + size, y - size), (x - size, y + size), 10)
        elif board[i] == "O":
            color = THECOLORS['yellow'] if highlighted else THECOLORS['lightblue']
            pygame.draw.circle(screen, color, (x, y), size, 10)

    # a végén kiírjuk az eredményt
    if winner is not None:
        if winner == "draw":
            text = "Döntetlen! (R: újra)"
        else:
            text = f"{winner} nyert! (R: újra)"
        label = font.render(text, True, THECOLORS['white'], THECOLORS['black'])
        screen.blit(label, label.get_rect(center=(WIDTH // 2, HEIGHT // 2)))

    pygame.display.set_caption(f"Tic Tac Toe - {current_player} jön")


board, current_player = new_game()
winner, win_line = None, None

running = True
while running:
    for event in pygame.event.get():
        if event.type == pygame.QUIT:
            running = False

        if event.type == pygame.KEYDOWN and event.key == pygame.K_r:
            board, current_player = new_game()
            winner, win_line = None, None

        if event.type == pygame.MOUSEBUTTONDOWN and winner is None:
            col = event.pos[0] // CELL_SIZE
            row = event.pos[1] // CELL_SIZE
            index = row * 3 + col
            if board[index] == "":
                board[index] = current_player
                winner, win_line = check_winner(board)
                if winner is None:
                    current_player = "O" if current_player == "X" else "X"

    draw_board(board, winner, win_line, current_player)
    pygame.display.flip()
    clock.tick(60)

pygame.quit()
sys.exit()
