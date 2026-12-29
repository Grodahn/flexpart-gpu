! Direct driver of the unmodified FLEXPART 11.2 profiles hanna and hanna_short for small ustar (#746).
!
! It sets the module state that adv_in_pbl hands to turbulence and contains no turbulence formula.
! Every number is written as its binary32 word, so a nonfinite result stays visible.
program ustar_floor_oracle
  use turbulence_mod, only: hanna, hanna_short, ust, wst, ol, h, zeta, sigu, sigv, sigw, dsigwdz, tlu, tlv, tlw
  implicit none
  integer :: unit_in, unit_out, states, heights, i, j
  real :: state(4), zts
  real, allocatable :: zetas(:)
  character(len=512) :: path

  call get_command_argument(1, path); open(newunit=unit_in, file=trim(path), status='old')
  call get_command_argument(2, path); open(newunit=unit_out, file=trim(path), status='new')
  read(unit_in,*) states, heights
  allocate(zetas(heights))
  read(unit_in,*) zetas
  do i=1,states
    read(unit_in,*) state
    do j=1,heights
      zts=zetas(j)*state(4)
      call set_state()
      call hanna(zts)
      write(unit_out,'(a,2(1x,i0),10(1x,z8.8))') 'H', i, j, zts, zeta, ust, sigu, sigv, sigw, dsigwdz, tlu, tlv, tlw
      call set_state()
      call hanna_short(zts)
      write(unit_out,'(a,2(1x,i0),6(1x,z8.8))') 'S', i, j, zts, zeta, ust, sigw, dsigwdz, tlw
    end do
  end do
  close(unit_out)

contains

  subroutine set_state()
    ust=state(1); wst=state(2); ol=state(3); h=state(4)
    zeta=zts/h
    ! hanna_short limits the horizontal time scales without setting them.
    sigu=0.; sigv=0.; sigw=0.; dsigwdz=0.; tlu=0.; tlv=0.; tlw=0.
  end subroutine set_state

end program ustar_floor_oracle
