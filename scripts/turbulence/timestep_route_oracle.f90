! Direct driver of the unmodified FLEXPART 11.2 `advance` for the #630 timestep arms.
!
! Every arm starts from the #635 release state and runs complete synchronization intervals. The
! local steps inside an interval become visible by repeating `advance` from the same interval start
! with LSYNCTIME = the time at which each used step ends. The last of these calls is the complete
! interval, and the next interval continues from it. The driver contains no turbulence formula.
!
! A fixed arm sets ctl = 0 and mintime = local step, so that the original proposal
! max(int(bound*ctl), mintime) is the local step. The adaptive arm keeps ctl = 1/5 and mintime = 1.
!
! `advance` does not return its table index. The driver draws it from the saved ran3 state with the
! expression of advance_mod.f90:160 and writes the numbers that turbulence_pbl then reads.
!
!   timestep_route_oracle <input> <output>
program timestep_route_oracle
  use par_mod, only: dp, maxrand
  use com_mod
  use point_mod, only: grid_dx => dx, grid_dy => dy, grid_xlon0 => xlon0, grid_ylat0 => ylat0
  use windfields_mod
  use interpol_mod, only: alloc_interpol
  use random_mod, only: alloc_random, dealloc_random, gasdev1, ran3, iseed1, ran3_iff, ran3_inext, ran3_inextp, ma
  use particle_mod, only: part, particle
  use advance_mod, only: advance
  use turbulence_mod, only: hanna, sigw
  implicit none
  integer, parameter :: memory_interval=8192   ! a power of two keeps constant fields exact in time interpolation
  integer :: unit_in, unit_out, profiles, lanes, arms, intervals, outer, i, a
  real :: wind_u, wind_v
  real, allocatable :: p_ust(:), p_wst(:), p_ol(:), p_h(:), start(:,:)
  integer, allocatable :: lane_id(:), lane_profile(:), lane_sign(:), lane_step(:), step(:), substeps(:)
  character(len=16), allocatable :: arm(:)
  character(len=512) :: path_in, path_out
  type :: random_state
    integer :: seed, iff, inext, inextp, table(55)
  end type random_state

  call get_command_argument(1, path_in); open(newunit=unit_in, file=trim(path_in), status='old', action='read')
  call get_command_argument(2, path_out); open(newunit=unit_out, file=trim(path_out), status='new', action='write')
  read(unit_in,*) profiles, lanes, arms, intervals, outer
  read(unit_in,*) wind_u, wind_v
  allocate(p_ust(profiles), p_wst(profiles), p_ol(profiles), p_h(profiles))
  allocate(lane_id(lanes), lane_profile(lanes), lane_sign(lanes), lane_step(lanes), start(4,lanes))
  allocate(arm(arms), step(arms), substeps(arms))
  do i=1,profiles
    read(unit_in,*) p_ust(i), p_wst(i), p_ol(i), p_h(i)
  end do
  do i=1,lanes
    read(unit_in,*) lane_id(i), lane_profile(i), start(:,i), lane_sign(i), lane_step(i)
  end do
  do i=1,arms
    read(unit_in,*) arm(i), step(i), substeps(i)
  end do
  close(unit_in)

  call prepare_grid
  call make_default_table
  do a=1,arms
    call run(a)
  end do
  close(unit_out)

contains

  subroutine prepare_grid
    nxmax=3; nymax=3; nx=3; ny=3; nxfield=3; nxmin1=2; nymin1=2
    nuvzmax=3; nwzmax=3; nzmax=3; nuvz=3; nwz=3; nz=3; nmixz=3
    numbnests=0; xglobal=.false.; sglobal=.false.; nglobal=.false.
    lcw=.false.; lcwsum=.false.; ipin=0; loutrestart=-1; iout=1
    grid_dx=1.; grid_dy=1.; grid_xlon0=0.; grid_ylat0=0.; dxconst=1./111200.; dyconst=1./111200.
    memind(1)=1; memind(2)=2; memind(3)=1; memtime(1)=0; memtime(2)=memory_interval
    DRYDEP=.false.; mdomainfill=0; numthreads=1; nspec=1; maxspec=1; ldirect=1
    ! readoptions_mod.f90:645-653,786-794 for CTL >= 0.1, CBLFLAG 0, LTURBULENCE 1.
    turbswitch=.true.; cblflag=0; method=1
    lturbulence=1; lmesoscale_turb=.false.; lsettling=.false.
    if (log_interpol) error stop 'unexpected original configuration'
    call alloc_fixedfields
    call alloc_windfields
    call alloc_com
    call alloc_interpol
    call alloc_random(1)
    height(1:3)=[0., 1024., 16384.]
    uu=wind_u; vv=wind_v; ww=0.; rho=1.; drhodz=0.; tt=280.; tropopause=12000.
    allocate(part(lanes))
  end subroutine prepare_grid

  ! FLEXPART.f90:191,227-234.
  subroutine make_default_table
    integer :: j, idummy
    idummy=-320
    rannumb=0.
    do j=1,maxrand-1,2
      call gasdev1(idummy,rannumb(j),rannumb(j+1))
    end do
    call gasdev1(idummy,rannumb(maxrand),rannumb(maxrand-1))
  end subroutine make_default_table

  subroutine run(a)
    integer, intent(in) :: a
    integer :: lane, interval
    logical :: adaptive
    ! The ran3 state of a new model start.
    call dealloc_random
    call alloc_random(1)
    adaptive=step(a)==0
    ifine=substeps(a); fine=1./real(ifine)
    if (adaptive) then
      ctl=1./5.; mintime=1
    else
      ctl=0.; mintime=step(a)
    end if
    write(unit_out,'(2(a,1x),2(l1,1x),6(i0,1x),es16.9)') 'C', trim(arm(a)), turbswitch, lmesoscale_turb, &
      cblflag, method, mintime, ifine, outer, maxrand, ctl
    do lane=1,lanes
      call release(lane, adaptive)
      write(unit_out,'(2(a,1x),i0,4(1x,es16.9),2(1x,i0))') 'S', trim(arm(a)), lane_id(lane), &
        real(part(lane)%z), part(lane)%turbvel%u, part(lane)%turbvel%v, part(lane)%turbvel%w, &
        part(lane)%icbt, part(lane)%idt
    end do
    ! The order of timemanager_mod.f90: all particles, then the next interval.
    do interval=1,intervals
      do lane=1,lanes
        call run_interval(a, lane, interval, adaptive)
      end do
    end do
  end subroutine run

  subroutine run_interval(a, lane, interval, adaptive)
    integer, intent(in) :: a, lane, interval
    logical, intent(in) :: adaptive
    type(particle) :: interval_start
    type(random_state) :: random_start
    integer :: itime, elapsed, used, proposal, ordinal, cursor, profile
    itime=(interval-1)*outer
    profile=lane_profile(lane)
    hmix=p_h(profile); ustar=p_ust(profile); wstar=p_wst(profile); oli=1./p_ol(profile)
    interval_start=part(lane)
    call save_random(random_start)
    cursor=int(ran3(iseed1(0),0)*real(maxrand-1))+1
    if (cursor+outer*(3+ifine)>maxrand) error stop 'the table index wraps in this interval'
    elapsed=0; ordinal=0; proposal=part(lane)%idt
    do while (elapsed<outer)
      ordinal=ordinal+1
      used=min(proposal, outer-elapsed)
      elapsed=elapsed+used
      part(lane)=interval_start
      call restore_random(random_start)
      lsynctime=elapsed
      call advance(itime, lane, 0)
      if (part(lane)%nstop) error stop 'the original stopped a particle'
      ! The velocity scale of the next step, as in the boundary comparison of #62.
      call hanna(real(part(lane)%z))
      write(unit_out,'(2(a,1x),5(i0,1x),5(es16.9,1x),i0,1x,i0)') 'L', trim(arm(a)), lane_id(lane), interval, &
        ordinal, used, elapsed, real(part(lane)%z), part(lane)%turbvel%u, part(lane)%turbvel%v, &
        part(lane)%turbvel%w, sigw, part(lane)%icbt, part(lane)%idt
      if (.not.adaptive) write(unit_out,'(2(a,1x),3(i0,1x),*(es16.9,1x))') 'N', trim(arm(a)), lane_id(lane), &
        interval, ordinal, rannumb(cursor:cursor+1), rannumb(cursor+3:cursor+2+ifine)
      ! turbulence_mod.f90:75,184: two horizontal numbers, then the final value of the loop index.
      cursor=cursor+2+ifine+1
      proposal=part(lane)%idt
    end do
  end subroutine run_interval

  subroutine save_random(state)
    type(random_state), intent(out) :: state
    state%seed=iseed1(0); state%iff=ran3_iff(0); state%inext=ran3_inext(0); state%inextp=ran3_inextp(0)
    state%table=ma(:,0)
  end subroutine save_random

  subroutine restore_random(state)
    type(random_state), intent(in) :: state
    iseed1(0)=state%seed; ran3_iff(0)=state%iff; ran3_inext(0)=state%inext; ran3_inextp(0)=state%inextp
    ma(:,0)=state%table
  end subroutine restore_random

  ! The declared state of #635 on a grid point.
  subroutine release(lane, adaptive)
    integer, intent(in) :: lane
    logical, intent(in) :: adaptive
    part(lane)%xlon=1._dp; part(lane)%ylat=1._dp; part(lane)%z=real(start(1,lane),dp)
    part(lane)%turbvel%u=start(2,lane); part(lane)%turbvel%v=start(3,lane); part(lane)%turbvel%w=start(4,lane)
    part(lane)%mesovel%u=0.; part(lane)%mesovel%v=0.; part(lane)%mesovel%w=0.
    part(lane)%icbt=int(lane_sign(lane),2); part(lane)%settling=0.
    part(lane)%idt=mintime
    if (adaptive) part(lane)%idt=lane_step(lane)
    part(lane)%nstop=.false.; part(lane)%alive=.true.; part(lane)%tstart=0
    part(lane)%npoint=1; part(lane)%nclass=1
  end subroutine release
end program timestep_route_oracle
