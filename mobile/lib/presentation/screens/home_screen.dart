import 'package:flutter_bloc/flutter_bloc.dart';
import 'package:go_router/go_router.dart';
import 'package:pbl_skin_problem_detector/business/cubit/auth_cubit.dart';
import 'package:pbl_skin_problem_detector/business/cubit/home_cubit.dart';
import 'package:pbl_skin_problem_detector/business/cubit/home_state.dart';
import 'package:pbl_skin_problem_detector/business/cubit/scan_cubit.dart';
import 'package:pbl_skin_problem_detector/data/models/history_item.dart';
import 'package:pbl_skin_problem_detector/data/services/history/history.dart';
import 'package:pbl_skin_problem_detector/presentation/screens/articles_screen.dart';
import 'package:pbl_skin_problem_detector/presentation/screens/profile_screen.dart';
import 'package:pbl_skin_problem_detector/presentation/theme/app_colors.dart';
import 'package:pbl_skin_problem_detector/presentation/theme/app_font.dart';
import 'package:pbl_skin_problem_detector/presentation/widgets/app_bottom_nav.dart';
import 'package:pbl_skin_problem_detector/presentation/widgets/app_widgets.dart';
import 'package:pbl_skin_problem_detector/presentation/widgets/auth_network_image.dart';
import 'package:shadcn_flutter/shadcn_flutter.dart';

/// Indeks tab di [HomeCubit]. Profil & Artikel tidak ada di bottom nav;
/// dibuka lewat avatar / quick action / kartu "Untukmu".
const _tabHome = 0;
const _tabArticles = 1;
const _tabProfile = 2;

class HomeScreen extends StatelessWidget {
  const HomeScreen({super.key});

  @override
  Widget build(BuildContext context) {
    return BlocBuilder<HomeCubit, HomeState>(
      builder: (context, state) {
        return Scaffold(
          backgroundColor: AppColors.page,
          footers: [
            AppBottomNav(
              currentIndex: state.tabIndex == _tabHome ? 0 : -1,
              profileSelected: state.tabIndex == _tabProfile,
              onChanged: (index) => handleBottomNavTap(
                context,
                index,
                current: NavIndex.home,
                onHome: () => context.read<HomeCubit>().setTab(_tabHome),
              ),
              onProfile: () => context.read<HomeCubit>().setTab(_tabProfile),
            ),
          ],
          child: switch (state.tabIndex) {
            _tabArticles => const ArticlesScreen(),
            _tabProfile => const ProfileScreen(),
            _ => const _HomeTab(),
          },
        );
      },
    );
  }
}

// ───────────────────────────── Tab Beranda ─────────────────────────────

class _HomeTab extends StatelessWidget {
  const _HomeTab();

  @override
  Widget build(BuildContext context) {
    final name =
        context.watch<AuthCubit>().state.user?.displayName ?? 'Pengguna';
    final scan = context.watch<ScanCubit>().state;
    final photosDone = [
      scan.session.frontPath,
      scan.session.leftPath,
      scan.session.rightPath,
    ].whereType<String>().length;
    final progress = (photosDone / 3).clamp(0.0, 1.0);
    final progressPct = (progress * 100).round();

    return DecoratedBox(
      decoration: const BoxDecoration(
        gradient: LinearGradient(
          begin: Alignment.topCenter,
          end: Alignment.bottomCenter,
          colors: [AppColors.muted, AppColors.page, Color(0xFFFFF8FA)],
        ),
      ),
      child: Stack(
        children: [
          Column(
            children: [
              SizedBox(height: AppHeader.barHeight(context) + 6),
              Expanded(
                child: ListView(
                  padding: const EdgeInsets.fromLTRB(20, 4, 20, 28),
                  children: [
                    Text.rich(
                      TextSpan(
                        style: appFont(
                          fontSize: 28,
                          fontWeight: FontWeight.w800,
                          color: AppColors.ink,
                          height: 1.2,
                        ),
                        children: [
                          const TextSpan(text: 'Halo, '),
                          TextSpan(
                            text: name,
                            style: appFont(
                              fontSize: 28,
                              fontWeight: FontWeight.w800,
                              color: AppColors.brand,
                            ),
                          ),
                        ],
                      ),
                    ),
                    const Gap(6),
                    Text(
                      'Mari rawat kulitmu hari ini',
                      style: appFont(
                        fontSize: 14,
                        color: AppColors.inkMuted,
                        height: 1.4,
                      ),
                    ),
                    const Gap(20),
                    _RoutineCard(
                      progress: progress,
                      progressLabel: '$progressPct%',
                      subtitle: photosDone == 0
                          ? '3 langkah · Siap mulai'
                          : '$photosDone/3 foto · Lanjutkan',
                      onTap: () => context.push('/scan'),
                    ),
                    const Gap(16),
                    Row(
                      children: [
                        Expanded(
                          child: _QuickAction(
                            icon: LucideIcons.scanFace,
                            label: 'AI scan',
                            tint: AppColors.brandSoft,
                            iconColor: AppColors.brand,
                            onTap: () => context.push('/scan'),
                          ),
                        ),
                        const Gap(10),
                        Expanded(
                          child: _QuickAction(
                            icon: LucideIcons.bookOpen,
                            label: 'Artikel',
                            tint: const Color(0xFFE8F5E9),
                            iconColor: const Color(0xFF2E7D32),
                            onTap: () =>
                                context.read<HomeCubit>().setTab(_tabArticles),
                          ),
                        ),
                        const Gap(10),
                        Expanded(
                          child: _QuickAction(
                            icon: LucideIcons.user,
                            label: 'Profil',
                            tint: AppColors.accentSoft,
                            iconColor: AppColors.accent,
                            onTap: () =>
                                context.read<HomeCubit>().setTab(_tabProfile),
                          ),
                        ),
                      ],
                    ),
                    const Gap(24),
                    _SectionHeader(
                      title: 'Yang bisa anda baca',
                      action: 'Lihat semua',
                      onAction: () =>
                          context.read<HomeCubit>().setTab(_tabArticles),
                    ),
                    const Gap(12),
                    _ForYouCard(
                      onTap: () =>
                          context.read<HomeCubit>().setTab(_tabArticles),
                    ),
                    const Gap(24),
                    _SectionHeader(
                      title: 'Riwayat terakhir',
                      action: 'Lihat semua',
                      onAction: () => context.go('/history'),
                    ),
                    const Gap(12),
                    const _LatestHistoryCard(),
                  ],
                ),
              ),
            ],
          ),
          Positioned(
            top: 0,
            left: 0,
            right: 0,
            child: AppHeader(
              backgroundColor: AppColors.muted,
              onProfile: () => context.read<HomeCubit>().setTab(_tabProfile),
            ),
          ),
        ],
      ),
    );
  }
}

class _SoftCard extends StatelessWidget {
  const _SoftCard({
    required this.child,
    this.padding = const EdgeInsets.all(16),
    this.color = AppColors.white,
    this.onTap,
  });

  final Widget child;
  final EdgeInsetsGeometry padding;
  final Color color;
  final VoidCallback? onTap;

  @override
  Widget build(BuildContext context) {
    final card = Container(
      width: double.infinity,
      padding: padding,
      decoration: BoxDecoration(
        color: color,
        borderRadius: BorderRadius.circular(24),
        boxShadow: [
          BoxShadow(
            color: AppColors.ink.withValues(alpha: 0.05),
            blurRadius: 18,
            offset: const Offset(0, 6),
          ),
        ],
      ),
      child: child,
    );
    if (onTap == null) return card;
    return GestureDetector(
      onTap: onTap,
      behavior: HitTestBehavior.opaque,
      child: card,
    );
  }
}

class _RoutineCard extends StatelessWidget {
  const _RoutineCard({
    required this.progress,
    required this.progressLabel,
    required this.subtitle,
    required this.onTap,
  });

  final double progress;
  final String progressLabel;
  final String subtitle;
  final VoidCallback onTap;

  @override
  Widget build(BuildContext context) {
    return _SoftCard(
      onTap: onTap,
      child: Row(
        children: [
          Container(
            width: 48,
            height: 48,
            decoration: BoxDecoration(
              color: AppColors.accentSoft,
              borderRadius: BorderRadius.circular(14),
            ),
            child: const Icon(
              LucideIcons.sun,
              size: 22,
              color: AppColors.amber,
            ),
          ),
          const Gap(14),
          Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(
                  'Pemeriksaan Jerawat',
                  style: appFont(fontSize: 15, fontWeight: FontWeight.w700),
                ),
                const Gap(2),
                Text(
                  subtitle,
                  style: appFont(fontSize: 12, color: AppColors.inkMuted),
                ),
              ],
            ),
          ),
          const Gap(10),
          SizedBox(
            width: 72,
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.end,
              children: [
                Text(
                  progressLabel,
                  style: appFont(
                    fontSize: 13,
                    fontWeight: FontWeight.w700,
                    color: AppColors.brand,
                  ),
                ),
                const Gap(6),
                ClipRRect(
                  borderRadius: BorderRadius.circular(999),
                  child: LinearProgressIndicator(
                    value: progress <= 0 ? 0.04 : progress,
                    minHeight: 6,
                    backgroundColor: AppColors.muted,
                    color: AppColors.brand,
                  ),
                ),
              ],
            ),
          ),
        ],
      ),
    );
  }
}

class _QuickAction extends StatelessWidget {
  const _QuickAction({
    required this.icon,
    required this.label,
    required this.tint,
    required this.iconColor,
    required this.onTap,
  });

  final IconData icon;
  final String label;
  final Color tint;
  final Color iconColor;
  final VoidCallback onTap;

  @override
  Widget build(BuildContext context) {
    return _SoftCard(
      onTap: onTap,
      padding: const EdgeInsets.symmetric(vertical: 16, horizontal: 10),
      child: Column(
        children: [
          Container(
            width: 42,
            height: 42,
            decoration: BoxDecoration(
              color: tint,
              borderRadius: BorderRadius.circular(12),
            ),
            child: Icon(icon, size: 20, color: iconColor),
          ),
          const Gap(10),
          Text(
            label,
            maxLines: 1,
            overflow: TextOverflow.ellipsis,
            style: appFont(fontSize: 12, fontWeight: FontWeight.w600),
          ),
        ],
      ),
    );
  }
}

class _SectionHeader extends StatelessWidget {
  const _SectionHeader({
    required this.title,
    required this.action,
    required this.onAction,
  });

  final String title;
  final String action;
  final VoidCallback onAction;

  @override
  Widget build(BuildContext context) {
    return Row(
      children: [
        Text(title, style: appFont(fontSize: 17, fontWeight: FontWeight.w700)),
        const Spacer(),
        GestureDetector(
          onTap: onAction,
          child: Row(
            mainAxisSize: MainAxisSize.min,
            children: [
              Text(
                action,
                style: appFont(
                  fontSize: 12.5,
                  fontWeight: FontWeight.w600,
                  color: AppColors.brand,
                ),
              ),
              const Gap(2),
              const Icon(
                LucideIcons.chevronRight,
                size: 16,
                color: AppColors.brand,
              ),
            ],
          ),
        ),
      ],
    );
  }
}

class _ForYouCard extends StatelessWidget {
  const _ForYouCard({required this.onTap});

  final VoidCallback onTap;

  @override
  Widget build(BuildContext context) {
    return _SoftCard(
      color: AppColors.brand,
      padding: const EdgeInsets.all(18),
      onTap: onTap,
      child: Row(
        children: [
          Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Container(
                  padding: const EdgeInsets.symmetric(
                    horizontal: 10,
                    vertical: 5,
                  ),
                  decoration: BoxDecoration(
                    color: AppColors.white.withValues(alpha: 0.2),
                    borderRadius: BorderRadius.circular(999),
                  ),
                  child: Row(
                    mainAxisSize: MainAxisSize.min,
                    children: [
                      const Icon(
                        LucideIcons.clock,
                        size: 12,
                        color: AppColors.white,
                      ),
                      const Gap(5),
                      Text(
                        '3 menit',
                        style: appFont(
                          fontSize: 11,
                          fontWeight: FontWeight.w600,
                          color: AppColors.white,
                        ),
                      ),
                    ],
                  ),
                ),
                const Gap(14),
                Text(
                  'Cara scan wajah\nyang benar',
                  style: appFont(
                    fontSize: 20,
                    fontWeight: FontWeight.w800,
                    color: AppColors.white,
                    height: 1.2,
                  ),
                ),
                const Gap(16),
                Container(
                  padding: const EdgeInsets.symmetric(
                    horizontal: 14,
                    vertical: 9,
                  ),
                  decoration: BoxDecoration(
                    color: AppColors.white,
                    borderRadius: BorderRadius.circular(999),
                  ),
                  child: Row(
                    mainAxisSize: MainAxisSize.min,
                    children: [
                      Text(
                        'Baca sekarang',
                        style: appFont(
                          fontSize: 12.5,
                          fontWeight: FontWeight.w700,
                          color: AppColors.brand,
                        ),
                      ),
                      const Gap(4),
                      const Icon(
                        LucideIcons.arrowRight,
                        size: 14,
                        color: AppColors.brand,
                      ),
                    ],
                  ),
                ),
              ],
            ),
          ),
          const Gap(12),
          ClipRRect(
            borderRadius: BorderRadius.circular(18),
            child: SizedBox(
              width: 96,
              height: 110,
              child: Stack(
                fit: StackFit.expand,
                children: [
                  Image.asset(
                    'assets/images/acne_people.png',
                    fit: BoxFit.cover,
                    alignment: const Alignment(0, -0.2),
                  ),
                  Center(
                    child: Container(
                      width: 36,
                      height: 36,
                      decoration: const BoxDecoration(
                        color: AppColors.white,
                        shape: BoxShape.circle,
                      ),
                      child: const Icon(
                        LucideIcons.play,
                        size: 16,
                        color: AppColors.brand,
                      ),
                    ),
                  ),
                ],
              ),
            ),
          ),
        ],
      ),
    );
  }
}

class _LatestHistoryCard extends StatefulWidget {
  const _LatestHistoryCard();

  @override
  State<_LatestHistoryCard> createState() => _LatestHistoryCardState();
}

class _LatestHistoryCardState extends State<_LatestHistoryCard> {
  Future<HistoryItem?>? _future;
  var _started = false;

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    if (_started) return;
    _started = true;
    final history = context.read<HistoryService>();
    _future = _loadLatest(history);
  }

  Future<HistoryItem?> _loadLatest(HistoryService history) async {
    try {
      final result = await history.list(limit: 1);
      if (result.items.isEmpty) return null;
      return result.items.first;
    } catch (_) {
      return null;
    }
  }

  String _relativeWhen(DateTime value) {
    final local = value.toLocal();
    final now = DateTime.now();
    final today = DateTime(now.year, now.month, now.day);
    final day = DateTime(local.year, local.month, local.day);
    final h = local.hour.toString().padLeft(2, '0');
    final m = local.minute.toString().padLeft(2, '0');
    if (day == today) return 'Hari ini · $h:$m';
    if (day == today.subtract(const Duration(days: 1))) {
      return 'Kemarin · $h:$m';
    }
    return '${local.day}/${local.month}/${local.year} · $h:$m';
  }

  @override
  Widget build(BuildContext context) {
    final future = _future;
    if (future == null) {
      return const SizedBox(height: 96);
    }
    return FutureBuilder<HistoryItem?>(
      future: future,
      builder: (context, snapshot) {
        if (snapshot.connectionState == ConnectionState.waiting) {
          return _SoftCard(
            padding: const EdgeInsets.all(18),
            child: Row(
              children: [
                Container(
                  width: 72,
                  height: 72,
                  decoration: BoxDecoration(
                    color: AppColors.muted,
                    borderRadius: BorderRadius.circular(18),
                  ),
                ),
                const Gap(14),
                Expanded(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Container(
                        height: 12,
                        width: 120,
                        decoration: BoxDecoration(
                          color: AppColors.muted,
                          borderRadius: BorderRadius.circular(8),
                        ),
                      ),
                      const Gap(10),
                      Container(
                        height: 10,
                        width: 80,
                        decoration: BoxDecoration(
                          color: AppColors.muted,
                          borderRadius: BorderRadius.circular(8),
                        ),
                      ),
                    ],
                  ),
                ),
              ],
            ),
          );
        }

        final item = snapshot.data;
        if (item == null) {
          return _SoftCard(
            onTap: () => context.push('/scan'),
            padding: const EdgeInsets.all(16),
            child: Row(
              children: [
                Container(
                  width: 64,
                  height: 64,
                  decoration: BoxDecoration(
                    color: AppColors.brandSoft,
                    borderRadius: BorderRadius.circular(18),
                  ),
                  child: const Icon(
                    LucideIcons.scanFace,
                    color: AppColors.brand,
                    size: 26,
                  ),
                ),
                const Gap(14),
                Expanded(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Text(
                        'Belum ada riwayat',
                        style: appFont(
                          fontSize: 14,
                          fontWeight: FontWeight.w700,
                        ),
                      ),
                      const Gap(4),
                      Text(
                        'Scan wajah untuk menyimpan hasilnya di sini',
                        style: appFont(
                          fontSize: 12.5,
                          color: AppColors.inkMuted,
                          height: 1.35,
                        ),
                      ),
                    ],
                  ),
                ),
                const Icon(
                  LucideIcons.chevronRight,
                  size: 18,
                  color: AppColors.brand,
                ),
              ],
            ),
          );
        }

        final gradeColor = AppColors.gradeColor(item.grade);
        return _SoftCard(
          onTap: () => context.push('/history/${item.id}'),
          padding: const EdgeInsets.all(12),
          child: Row(
            children: [
              AuthNetworkImage(
                path: item.photos.front,
                width: 72,
                height: 72,
                borderRadius: BorderRadius.circular(18),
              ),
              const Gap(14),
              Expanded(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Text(
                      _relativeWhen(item.createdAt),
                      style: appFont(
                        fontSize: 11.5,
                        color: AppColors.inkMuted,
                        fontWeight: FontWeight.w500,
                      ),
                    ),
                    const Gap(4),
                    Text(
                      'Tingkat ${item.grade} · ${item.gradeLabel}',
                      style: appFont(
                        fontSize: 15,
                        fontWeight: FontWeight.w800,
                        color: AppColors.ink,
                      ),
                    ),
                    const Gap(8),
                    Container(
                      padding: const EdgeInsets.symmetric(
                        horizontal: 10,
                        vertical: 4,
                      ),
                      decoration: BoxDecoration(
                        color: gradeColor.withValues(alpha: 0.16),
                        borderRadius: BorderRadius.circular(999),
                      ),
                      child: Text(
                        item.resultSource == 'ml'
                            ? 'Analisis foto'
                            : 'Dari interview',
                        style: appFont(
                          fontSize: 11,
                          fontWeight: FontWeight.w700,
                          color: gradeColor,
                        ),
                      ),
                    ),
                  ],
                ),
              ),
              const Gap(8),
              Container(
                width: 36,
                height: 36,
                decoration: BoxDecoration(
                  color: AppColors.brandSoft,
                  shape: BoxShape.circle,
                ),
                child: const Icon(
                  LucideIcons.chevronRight,
                  size: 18,
                  color: AppColors.brand,
                ),
              ),
            ],
          ),
        );
      },
    );
  }
}
