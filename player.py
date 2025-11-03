import socket
import pygame
import select
import time
import argparse

from config import *
from utils import send_json, pump_recv

class TableHockeyClient:
    def __init__(self, server_ip: str, server_port: int):
        self.server_ip = server_ip
        self.server_port = server_port
        self.screen = None
        self.clock = None
        self.font = None
        self.bigfont = None
        self.sock = None

        # Game state for client rendering and controls
        self.player_id = None
        self.paddles = {
            "left": {"y": FIELD_HEIGHT//2 - BAR_HEIGHT//2},
            "right": {"y": FIELD_HEIGHT//2 - BAR_HEIGHT//2}
        }
        self.ball = {"x": FIELD_WIDTH//2, "y": FIELD_HEIGHT//2}
        self.score = {"left": 0, "right": 0}
        self.seconds_left = GAME_DURATION
        self.game_over = False
        self.keys_state = {"up": False, "down": False}

        # Network read buffer
        self.buffer = bytearray()

    def setup_display(self):
        pygame.init()
        icon_surface = pygame.image.load("hockey.jpg")
        pygame.display.set_icon(icon_surface)
        pygame.display.set_caption("Hockey Game - Brazil vs Germany")
        self.screen = pygame.display.set_mode((FIELD_WIDTH, FIELD_HEIGHT))
        self.clock = pygame.time.Clock()
        self.font = pygame.font.SysFont("Arial", 18, bold=True)
        self.bigfont = pygame.font.SysFont("Arial", 48, bold=True)

    def connect_to_server(self):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except Exception:
            print("Warning: unable to enable low-latency TCP.")
        print(f"[Client] Connecting to {self.server_ip}:{self.server_port} ...")
        try:
            self.sock.settimeout(2.0)
            self.sock.connect((self.server_ip, self.server_port))
            self.sock.settimeout(None)
            self.sock.setblocking(False)
        except (ConnectionRefusedError, TimeoutError, OSError, socket.timeout) as e:
            print(f"[Client] Connection failed: {e}")
            pygame.quit()
            return False
        return True

    def notify_exit(self):
        try:
            self.sock.settimeout(0.3)
            send_json(self.sock, {"type": "bye"})
            try:
                self.sock.shutdown(socket.SHUT_WR)
            except OSError:
                pass
        except Exception:
            pass
        finally:
            try:
                self.sock.settimeout(None)
            except Exception as e:
                print(f"[Client] Error closing connection: {e}")

    def await_player_hello(self):
        hello_received = False
        t0 = time.monotonic()
        while not hello_received:
            r, _, _ = select.select([self.sock], [], [], 0.1)
            for _ in r:
                msgs, self.buffer = pump_recv(self.sock, self.buffer)
                for msg in msgs:
                    if msg.get("type") == "hello":
                        self.player_id = msg["player"]
                        hello_received = True
            if time.monotonic() - t0 > 6.0:
                print("[Client] Timeout waiting for server hello.")
                pygame.quit()
                return False
        return True

    def game_loop(self):
        running = True
        while running:
            # -- User events --
            for event in pygame.event.get():
                if event.type == pygame.QUIT:
                    self.notify_exit()
                    running = False
                elif event.type == pygame.KEYDOWN:
                    if event.key in (pygame.K_UP, pygame.K_w):
                        self.keys_state["up"] = True
                    elif event.key in (pygame.K_DOWN, pygame.K_s):
                        self.keys_state["down"] = True
                    elif event.key == pygame.K_ESCAPE:
                        self.notify_exit()
                        running = False
                elif event.type == pygame.KEYUP:
                    if event.key in (pygame.K_UP, pygame.K_w):
                        self.keys_state["up"] = False
                    elif event.key in (pygame.K_DOWN, pygame.K_s):
                        self.keys_state["down"] = False

            # Send input state
            try:
                send_json(self.sock, {"type": "input", "keys": self.keys_state})
            except Exception as e:
                print(f"[Client] Failed to send keys: {e}")
                running = False

            # Receive game state
            try:
                msgs, self.buffer = pump_recv(self.sock, self.buffer)
                for msg in msgs:
                    if msg.get("type") == "state":
                        self.ball = msg["ball"]
                        self.paddles["left"] = msg["p1"]
                        self.paddles["right"] = msg["p2"]
                        self.score["left"] = msg["score"]["p1"]
                        self.score["right"] = msg["score"]["p2"]
                        self.seconds_left = msg["time"]
                        self.game_over = msg.get("game_over", False)
                    elif msg.get("type") == "opponent_left":
                        print("[Client] Opponent disconnected. Exiting.")
                        running = False
            except Exception as e:
                print(f"[Client] Connection error: {e}")
                running = False

            self.render()
            self.clock.tick(FRAMES_PER_SECOND)

        # Cleanup
        try:
            self.sock.close()
        except Exception as e:
            print(f"[Client] Error closing socket: {e}")
        pygame.quit()

    def render(self):
        self.screen.fill(COLOR_BACKGROUND)
        # Field lines
        pygame.draw.rect(
            self.screen,
            COLOR_BORDER,
            (FIELD_MARGIN - 2, FIELD_MARGIN - 2, FIELD_WIDTH - 2 * FIELD_MARGIN + 4,
             FIELD_HEIGHT - 2 * FIELD_MARGIN + 4),
            2,
        )
        pygame.draw.line(
            self.screen,
            COLOR_MIDLINE,
            (FIELD_WIDTH // 2, FIELD_MARGIN),
            (FIELD_WIDTH // 2, FIELD_HEIGHT - FIELD_MARGIN),
            2,
        )
        # Draw paddles (bars) - three segments for each paddle!
        seg_h = BAR_HEIGHT // 3
        r_full = min(BAR_WIDTH // 2, BAR_HEIGHT // 2)
        r_top = min(BAR_WIDTH // 2, seg_h // 2)
        r_bot = min(BAR_WIDTH // 2, seg_h // 2)
        # LEFT paddle (top = red, middle = white, bottom = yellow)
        left_x = FIELD_MARGIN + 100
        left_y = int(self.paddles["left"]["y"])
        pygame.draw.rect(
            self.screen, COLOR_BAR_LEFT_TOP,
            (left_x, left_y, BAR_WIDTH, seg_h),
            border_top_left_radius=r_top, border_top_right_radius=r_top
        )
        pygame.draw.rect(
            self.screen, COLOR_BAR_LEFT_MIDDLE,
            (left_x, left_y + seg_h, BAR_WIDTH, seg_h)
        )
        pygame.draw.rect(
            self.screen, COLOR_BAR_LEFT_BOTTOM,
            (left_x, left_y + 2 * seg_h, BAR_WIDTH, BAR_HEIGHT - 2 * seg_h),
            border_bottom_left_radius=r_bot, border_bottom_right_radius=r_bot
        )
        # RIGHT paddle (top = yellow, middle = white, bottom = blue)
        right_x = FIELD_WIDTH - FIELD_MARGIN - BAR_WIDTH - 100
        right_y = int(self.paddles["right"]["y"])
        pygame.draw.rect(
            self.screen, COLOR_BAR_RIGHT_TOP,
            (right_x, right_y, BAR_WIDTH, seg_h),
            border_top_left_radius=r_top, border_top_right_radius=r_top
        )
        pygame.draw.rect(
            self.screen, COLOR_BAR_RIGHT_MIDDLE,
            (right_x, right_y + seg_h, BAR_WIDTH, seg_h)
        )
        pygame.draw.rect(
            self.screen, COLOR_BAR_RIGHT_BOTTOM,  # agora azul!
            (right_x, right_y + 2 * seg_h, BAR_WIDTH, BAR_HEIGHT - 2 * seg_h),
            border_bottom_left_radius=r_bot, border_bottom_right_radius=r_bot
        )
        # Draw goals
        goal_y = FIELD_HEIGHT // 2 - GOAL_HEIGHT // 2
        pygame.draw.rect(
            self.screen, COLOR_GOAL,
            (FIELD_MARGIN + 40, goal_y, GOAL_WIDTH, GOAL_HEIGHT)
        )
        pygame.draw.rect(
            self.screen, COLOR_GOAL,
            (FIELD_WIDTH - FIELD_MARGIN - GOAL_WIDTH - 40, goal_y, GOAL_WIDTH, GOAL_HEIGHT)
        )
        # Ball
        cx = int(self.ball["x"])
        cy = int(self.ball["y"])
        pygame.draw.circle(self.screen, COLOR_BALL, (cx, cy), BALL_DIAMETER // 2)
        # Score and timer
        score_text = self.font.render(f"{self.score['left']} : {self.score['right']}", True, COLOR_SCORE)
        timer_text = self.font.render(f"Time: {self.seconds_left:03d}s", True, COLOR_TIMER)
        self.screen.blit(score_text, (FIELD_WIDTH // 2 - score_text.get_width() // 2, 12))
        self.screen.blit(timer_text, (FIELD_WIDTH - timer_text.get_width() - 22, 12))
        # Player label
        who = "Your side: LEFT" if self.player_id == 1 else "Your side: RIGHT"
        label = self.font.render(who, True, COLOR_PLAYER_LABEL)
        self.screen.blit(label, (22, 12))
        if self.game_over:
            over = self.bigfont.render("GAME OVER", True, COLOR_GAME_OVER)
            self.screen.blit(over, (FIELD_WIDTH // 2 - over.get_width() // 2,
                                    FIELD_HEIGHT // 2 - over.get_height() // 2 - 20))
            winner = "Draw!"
            if self.score["left"] > self.score["right"]:
                winner = "Left Wins!"
            elif self.score["right"] > self.score["left"]:
                winner = "Right Wins!"
            win_text = self.font.render(winner, True, COLOR_WIN_MSG)
            self.screen.blit(win_text, (FIELD_WIDTH // 2 - win_text.get_width() // 2, FIELD_HEIGHT // 2 + 32))
        pygame.display.flip()

def main():
    parser = argparse.ArgumentParser(description="Hockey Game")
    parser.add_argument("--server", default="127.0.0.1", help="Server IP/hostname (e.g., 192.168.0.10)")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help=f"Server TCP port (default: {DEFAULT_PORT})")
    args = parser.parse_args()

    client = TableHockeyClient(args.server, args.port)
    client.setup_display()
    if not client.connect_to_server():
        return
    if not client.await_player_hello():
        return
    client.game_loop()

if __name__ == "__main__":
    main()